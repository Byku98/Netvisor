"""Session management and packet drill-down endpoints."""

from pathlib import Path

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session as DbSession

from src.auth.dependencies import get_current_user, require_auth
from src.db.engine import get_db
from src.db.models import AiChat, AiChatMessage, User
from src.db.models import Session as SessionModel
from src.schemas.topology import (
    FilteredPacketsResponse,
    SessionListItem,
    SessionRenameRequest,
    TopologyResponse,
)
from src.services.new_hosts import parse_new_hosts_window
from src.services.packet_source import (
    filter_packets,
    get_filter_endpoints,
    get_mode,
    get_packet_detail,
    get_stream_endpoints,
)
from src.services.pcap_store import release_pcap_reference
from src.services.tcp_analysis import parse_analysis_filter
from src.services.topology import load_topology, update_topology_filename
from src.services.tshark import check_tshark_available, parse_flag_filter

router = APIRouter()

# Session display-name cap (PATCH /sessions/{id})
_MAX_FILENAME_LEN = 200


@router.get("/sessions", response_model=list[SessionListItem])
def list_sessions(
    db: DbSession = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
    netvisor_session: str | None = Cookie(None),
):
    """List sessions for the current user (or anonymous cookie)."""
    query = db.query(SessionModel)

    if current_user:
        query = query.filter(SessionModel.user_id == current_user.id)
    elif netvisor_session:
        query = query.filter(SessionModel.cookie_id == netvisor_session)
    else:
        # No user and no cookie — return empty
        return []

    sessions = query.order_by(SessionModel.created_at.desc()).all()
    return [
        SessionListItem(
            id=s.id,
            filename=s.filename,
            totalPackets=s.total_packets,
            totalBytes=s.total_bytes,
            uniqueHosts=s.unique_hosts,
            durationSec=s.duration_sec,
            createdAt=s.created_at.isoformat() if s.created_at else "",
        )
        for s in sessions
    ]


@router.get("/sessions/{session_id}", response_model=TopologyResponse)
def get_session(session_id: str, db: DbSession = Depends(get_db)):
    """Get full topology for one session.

    Reads topology from the saved JSON file (no DB packet queries).
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return load_topology(session_id, filename=session.filename)
    except FileNotFoundError:
        raise HTTPException(
            status_code=410,
            detail="Topology file no longer exists on disk",
        ) from None


@router.patch("/sessions/{session_id}", response_model=SessionListItem)
def rename_session(
    session_id: str,
    body: SessionRenameRequest,
    db: DbSession = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
    netvisor_session: str | None = Cookie(None),
):
    """Rename a session's display filename (owner-only).

    Only the DB row's filename changes — file_checksum, source_files,
    paths and the topology payload are untouched. The cached topology
    JSON's filename field is patched too (best effort) so every reader
    of the cached file sees the new name; GET /sessions/{id} and the
    sessions list already override it from the DB row.

    Status codes:
    - 200: renamed, returns the updated SessionListItem.
    - 400: filename empty after strip, or longer than 200 chars.
    - 401: not logged in.
    - 403: the caller owns the session only via the anonymous cookie —
      renaming requires a logged-in account (no stable owner to authorize).
    - 404: session doesn't exist or belongs to another user (no
      existence leak across owners).
    - 422: body is not valid JSON, or missing/non-string "filename" key
      (FastAPI request-shape validation, before the handler runs).
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()

    if current_user is None:
        # The anonymous cookie owner of a cookie-owned session gets the
        # specific 403 (actionable: log in to rename); every other
        # unauthenticated caller gets the generic 401 — no existence leak.
        if (
            session is not None
            and session.user_id is None
            and session.cookie_id
            and netvisor_session == session.cookie_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Renaming requires a logged-in account",
            )
        raise HTTPException(status_code=401, detail="Not authenticated")

    # Owner-scoped 404: a session owned by someone else is indistinguishable
    # from a missing one.
    if session is None or session.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    new_name = body.filename.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Filename cannot be empty")
    if len(new_name) > _MAX_FILENAME_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Filename too long: max {_MAX_FILENAME_LEN} characters",
        )

    session.filename = new_name
    db.commit()
    db.refresh(session)

    # Keep the cached topology JSON in sync (best effort — the DB row is
    # the source of truth for every endpoint that displays the name).
    update_topology_filename(session_id, new_name)

    return SessionListItem(
        id=session.id,
        filename=session.filename,
        totalPackets=session.total_packets,
        totalBytes=session.total_bytes,
        uniqueHosts=session.unique_hosts,
        durationSec=session.duration_sec,
        createdAt=session.created_at.isoformat() if session.created_at else "",
    )


@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str,
    db: DbSession = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
    netvisor_session: str | None = Cookie(None),
):
    """Delete session, its PCAP file (or release the shared blob), and
    topology JSON file.

    Owner-only, scoped like GET /sessions: a logged-in user owns their
    sessions (user_id match); an anonymous caller owns a cookie-owned
    session when their netvisor_session cookie matches.

    Status codes:
    - 200: deleted ({"detail": "Session deleted", "sessionId": ...}).
    - 401: unauthenticated and not the anonymous cookie owner (a
      foreign/absent cookie answers 401 even for existing ids — no
      existence leak).
    - 404: session doesn't exist or belongs to another user (owner-only
      404, no existence leak across owners; a logged-in caller never
      sees anonymous cookie-only sessions).
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()

    if current_user is None:
        # The anonymous netvisor_session cookie owner of a cookie-owned
        # session may delete it (same scoping as GET /sessions and the
        # upload dedup); every other unauthenticated caller gets the
        # generic 401 — no existence leak.
        is_cookie_owner = (
            session is not None
            and session.user_id is None
            and session.cookie_id
            and netvisor_session == session.cookie_id
        )
        if not is_cookie_owner:
            raise HTTPException(status_code=401, detail="Not authenticated")
    elif session is None or session.user_id != current_user.id:
        # Owner-scoped 404 (same pattern as rename/export): a session
        # owned by someone else is indistinguishable from a missing one.
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = session.pcap_path
    topo_path = session.topology_json_path

    # Delete chats + messages explicitly BEFORE the parent row (issue #2):
    # on SQLite FKs are inert (no PRAGMA foreign_keys), so this is the only
    # cleanup; on external engines (NETVISOR_DB_URL, e.g. PostgreSQL) the
    # ondelete=CASCADE FKs fire on the parent delete instead, making these
    # statements a no-op. Kept unconditionally: idempotent on every dialect
    # and the delete ordering stays dialect-independent.
    db.query(AiChatMessage).filter(AiChatMessage.session_id == session_id).delete()
    db.query(AiChat).filter(AiChat.session_id == session_id).delete()

    # Delete the row FIRST — blob GC counts the references that REMAIN
    # after this session is gone.
    db.delete(session)
    db.commit()

    # Release the PCAP file: shared blob (pcapstore) → unlinked only when
    # the last reference is gone; legacy per-session file (data/pcaps/) →
    # always unlinked (its path belongs to this session alone).
    release_pcap_reference(db, pcap_path)

    # Delete topology JSON file (per-session, always)
    if topo_path:
        Path(topo_path).unlink(missing_ok=True)

    return {"detail": "Session deleted", "sessionId": session_id}


@router.get("/sessions/{session_id}/export")
def export_session(
    session_id: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
):
    """Download a session's PCAP file (logged-in owner only).

    Status codes:
    - 200: the PCAP blob as an attachment named after the session.
    - 401: not logged in.
    - 404: session doesn't exist, belongs to another user, or is an
      anonymous cookie-only session (no logged-in owner can exist) —
      one indistinguishable 404, no existence leak across owners
      (decision #21). A separate 404 (distinct detail) covers a PCAP
      file gone from disk.
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()

    # Owner-scoped 404 (same pattern as rename_session): a session owned
    # by someone else — or one with no logged-in owner at all — is
    # indistinguishable from a missing one. `user_id != current_user.id`
    # also covers the anonymous (user_id IS NULL) case.
    if session is None or session.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not session.pcap_path or not pcap_path.exists():
        raise HTTPException(status_code=404, detail="PCAP file not found on disk")

    # Browsers save the file under the session's display name; the blob's
    # extension (from pcap_path) is appended when the stored name lacks it.
    # Path separators are replaced so a renamed session like "a/b" cannot
    # produce a multi-segment (subdirectory) filename header.
    blob_ext = pcap_path.suffix
    download_name = session.filename.replace("/", "_").replace("\\", "_")
    if blob_ext and not download_name.lower().endswith(blob_ext.lower()):
        download_name = f"{download_name}{blob_ext}"

    return FileResponse(
        pcap_path,
        media_type="application/vnd.tcpdump.pcap",
        filename=download_name,
    )


@router.get("/sessions/{session_id}/packets", response_model=FilteredPacketsResponse)
def get_packets(
    session_id: str,
    protocol: str | None = Query(
        None,
        description="Filter by protocol (tcp, udp, http, dns, etc.)",
    ),
    protocol_exclude: str | None = Query(
        None,
        description="Exclude protocol(s) — same syntax as protocol",
    ),
    port: str | None = Query(
        None,
        description=(
            "Port(s) to match — accepts '443', '443, 8443', "
            "'443 or 8443', '443||8443' (OR semantics)"
        ),
    ),
    src_port: str | None = Query(None, description="Source port(s) — same syntax as port"),
    dst_port: str | None = Query(None, description="Destination port(s) — same syntax as port"),
    src_ip: str | None = Query(None, description="Filter by source IP"),
    dst_ip: str | None = Query(None, description="Filter by destination IP"),
    stream: int | None = Query(None, description="Filter by TCP stream index (Follow TCP Stream)"),
    ip: str | None = Query(None, description="Generic IP filter (src/dst/either per ip_direction)"),
    ip_direction: str = Query("any", description="IP match direction: src | dst | any"),
    subnet: str | None = Query(
        None,
        description="Subnet in CIDR, e.g. 192.168.1.0/24 (with subnet_scope)",
    ),
    subnet_scope: str = Query("all", description="Subnet scope: local | external | all"),
    search: str | None = Query(
        None,
        description=(
            "Case-insensitive substring across packet info, IPs, ports, "
            "protocol and payload bytes; hex syntax (0x... / de:ad) "
            "searches raw bytes (OR semantics; see GET /api/config searchFields)"
        ),
    ),
    syn_only: bool = Query(
        False,
        description="Only TCP SYN (no ACK) — connection attempts / scans",
    ),
    rst_only: bool = Query(False, description="Only TCP RST — rejections / aborted connections"),
    flags: str | None = Query(
        None,
        description=(
            "Comma-separated TCP flags that must ALL be set (AND): "
            "ack, psh, rst, fin, syn — case-insensitive; packets "
            "without a TCP layer are excluded"
        ),
    ),
    time_from: float | None = Query(
        None,
        description="Capture-time lower bound in epoch seconds (inclusive); null = off",
    ),
    time_to: float | None = Query(
        None,
        description="Capture-time upper bound in epoch seconds (inclusive); null = off",
    ),
    analysis: str | None = Query(
        None,
        description=(
            "Computed TCP analysis filter (comma-separated, OR within): "
            "retransmissions — TCP segments repeating an earlier sequence "
            "range in the same stream direction"
        ),
    ),
    new_hosts_window_s: str | None = Query(
        None,
        description=(
            "New-hosts window in seconds (positive float; absent = off): "
            "matches packets where at least one endpoint is within the "
            "window after its first packet in the capture"
        ),
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    db: DbSession = Depends(get_db),
):
    """Get filtered packet headers using tshark.

    Supports protocol, port, IP filtering — all processed by tshark
    directly from the PCAP file. No packets stored in DB.
    """
    # Validate the flag and analysis lists up front (shared classifiers) —
    # unknown names are a client error (400), not a silent no-op.
    try:
        parse_flag_filter(flags)
        parse_analysis_filter(analysis)
        new_hosts_window = parse_new_hosts_window(new_hosts_window_s)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    # Verify session exists
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    # Check packet source availability (tshark or scapy fallback)
    if not check_tshark_available() and get_mode() != "scapy":
        raise HTTPException(
            status_code=503,
                detail=(
                    "tshark is not installed or not accessible. "
                    "Install Wireshark/tshark for packet filtering."
                ),
        )

    try:
        result = filter_packets(
            pcap_path,
            protocol=protocol,
            protocol_exclude=protocol_exclude,
            port=port,
            src_port=src_port,
            dst_port=dst_port,
            src_ip=src_ip,
            dst_ip=dst_ip,
            stream=stream,
            ip=ip,
            ip_direction=ip_direction,
            subnet=subnet,
            subnet_scope=subnet_scope,
            search=search,
            syn_only=syn_only,
            rst_only=rst_only,
            flags=flags,
            time_from=time_from,
            time_to=time_to,
            analysis=analysis,
            new_hosts_window_s=new_hosts_window,
            page=page,
            page_size=page_size,
        )
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out filtering packets") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return FilteredPacketsResponse(**result)


@router.get("/sessions/{session_id}/packets/{packet_index}/payload")
def get_packet_payload(session_id: str, packet_index: int, db: DbSession = Depends(get_db)):
    """Lazy-load: extract raw packet bytes from the PCAP file.

    `packet_index` is the tshark frame number (1-indexed) as returned
    by the packet list endpoints.
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    # Use scapy to read just that one packet.
    # tshark frame numbers are 1-indexed; scapy PcapReader is 0-indexed,
    # so frame N is at scapy index N-1.
    from scapy.all import PcapReader

    try:
        with PcapReader(str(pcap_path)) as reader:
            for i, pkt in enumerate(reader):
                if i == packet_index - 1:
                    raw_bytes = bytes(pkt)
                    return {
                        "packetIndex": packet_index,
                        "length": len(raw_bytes),
                        "hex": raw_bytes.hex(),
                    }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read packet: {e}") from None

    raise HTTPException(status_code=404, detail=f"Packet index {packet_index} not found in capture")


@router.get("/sessions/{session_id}/packets/endpoints")
def get_filtered_endpoints(
    session_id: str,
    protocol: str | None = Query(None),
    protocol_exclude: str | None = Query(None),
    port: str | None = Query(None),
    src_port: str | None = Query(None),
    dst_port: str | None = Query(None),
    src_ip: str | None = Query(None),
    dst_ip: str | None = Query(None),
    stream: int | None = Query(None),
    ip: str | None = Query(None),
    ip_direction: str = Query("any"),
    subnet: str | None = Query(None),
    subnet_scope: str = Query("all"),
    search: str | None = Query(
        None,
        description=(
            "Case-insensitive substring across packet info, IPs, ports, "
            "protocol and payload bytes; hex syntax (0x... / de:ad) "
            "searches raw bytes (OR semantics; see GET /api/config searchFields)"
        ),
    ),
    syn_only: bool = Query(False),
    rst_only: bool = Query(False),
    flags: str | None = Query(
        None,
        description=(
            "Comma-separated TCP flags that must ALL be set (AND): "
            "ack, psh, rst, fin, syn — case-insensitive; packets "
            "without a TCP layer are excluded"
        ),
    ),
    time_from: float | None = Query(
        None,
        description="Capture-time lower bound in epoch seconds (inclusive); null = off",
    ),
    time_to: float | None = Query(
        None,
        description="Capture-time upper bound in epoch seconds (inclusive); null = off",
    ),
    analysis: str | None = Query(
        None,
        description=(
            "Computed TCP analysis filter (comma-separated, OR within): "
            "retransmissions — TCP segments repeating an earlier sequence "
            "range in the same stream direction"
        ),
    ),
    new_hosts_window_s: str | None = Query(
        None,
        description=(
            "New-hosts window in seconds (positive float; absent = off): "
            "matches packets where at least one endpoint is within the "
            "window after its first packet in the capture"
        ),
    ),
    db: DbSession = Depends(get_db),
):
    """Unique endpoint IPs of the packets matching the current filters —
    used to prune the graph to nodes that actually have matching packets."""
    # Validate the flag and analysis lists up front (shared classifiers) —
    # unknown names are a client error (400), not a silent no-op.
    try:
        parse_flag_filter(flags)
        parse_analysis_filter(analysis)
        new_hosts_window = parse_new_hosts_window(new_hosts_window_s)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    try:
        return get_filter_endpoints(
            pcap_path,
            protocol=protocol,
            protocol_exclude=protocol_exclude,
            port=port,
            src_port=src_port,
            dst_port=dst_port,
            src_ip=src_ip,
            dst_ip=dst_ip,
            stream=stream,
            ip=ip,
            ip_direction=ip_direction,
            subnet=subnet,
            subnet_scope=subnet_scope,
            search=search,
            syn_only=syn_only,
            rst_only=rst_only,
            flags=flags,
            time_from=time_from,
            time_to=time_to,
            analysis=analysis,
            new_hosts_window_s=new_hosts_window,
        )
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/sessions/{session_id}/streams/{stream}/endpoints")
def get_stream_eps(session_id: str, stream: int, db: DbSession = Depends(get_db)):
    """Get unique endpoint IPs of a TCP stream — for graph filtering
    when following a stream."""
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    try:
        return get_stream_endpoints(pcap_path, stream)
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/sessions/{session_id}/tshark-status")
def tshark_status():
    """Packet source info: tshark availability + active mode."""
    available = check_tshark_available()
    return {"available": available, "mode": get_mode()}


@router.get("/sessions/{session_id}/packets/{packet_index}/detail")
def get_packet_detail_endpoint(session_id: str, packet_index: int, db: DbSession = Depends(get_db)):
    """Full protocol dissection for a single packet.

    tshark -V when available; scapy fallback otherwise (simplified layers).
    """
    session = db.query(SessionModel).filter(SessionModel.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    pcap_path = Path(session.pcap_path)
    if not pcap_path.exists():
        raise HTTPException(status_code=410, detail="PCAP file no longer exists on disk")

    try:
        result = get_packet_detail(pcap_path, packet_index)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"Packet index {packet_index} not found"
        ) from None
    except TimeoutError:
        raise HTTPException(status_code=504, detail="tshark timed out dissecting packet") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return result