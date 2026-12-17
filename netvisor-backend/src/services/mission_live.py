"""Mission live topology (Branch 2, slice 3 milestone B) — the merged
growing graph behind the SSE live stream (design decisions #7 and #19).

One mission spans N agent hosts; every host streams its own chunk seq
namespace (PROTOCOL.md §4) and the mission's live view is ONE merged,
growing topology in the SAME Cytoscape shape as a session topology
(schemas/topology.py — the frontend consumes it directly).

Engine note: session topology is built from the scapy parse engine —
POST /api/pcap/upload parses with services.parser.parse_pcap(_bytes)
unconditionally (routes/pcap.py) and aggregates via services.topology;
the tshark/scapy mode switch (services.packet_source.get_mode) governs
the packet-TABLE filter endpoints, not topology building. Chunks are
therefore parsed with the same engine: gzip.decompress + parse_pcap_bytes
(services/parser.py), then folded into the incremental aggregate below —
which reproduces services.topology.build_topology's aggregation and the
device classifier's behavior exactly, one packet at a time.

Ordering and idempotency (PROTOCOL.md §4): chunks are APPLIED strictly
by seq per (mission, agent) — buffered retries may arrive out of order
(3A already stores any order), so the apply loop processes the
next-needed seq (contiguous prefix 0,1,2,...) per agent and STOPS at the
first gap; the agent's retries / a reconnect re-delivery fill it and the
next scheduled apply resumes. The capture_chunks.applied marker (flipped
in the same transaction that bumps capture_missions.bundled_bytes with
the UNCOMPRESSED pcap size) makes every apply idempotent: a re-scan —
next chunk, SSE reconnect drain, restart recovery — never double-applies.

Crash safety: the DB flip commits BEFORE the in-memory aggregate is
updated, and any post-commit failure drops the in-memory state so the
next access re-derives it deterministically from the applied chunk files
(same bytes, same (agent_cn, seq) order → same graph). The merged graph
is also persisted as JSON next to the chunks (topology.json in the
mission's chunk directory, fingerprinted against the applied set) so a
restart with NO new chunks serves the current state without re-parsing.

Decoupling: parsing/merging NEVER runs on the dialer session loop or
blocks the ack path — dialer._handle_chunk_frame calls schedule_apply()
after the ack, and a single daemon worker thread coalesces applies per
mission. apply_mission_chunks() is the synchronous core (also called
directly by tests and the SSE connect/terminal drains).
"""

import asyncio
import gzip
import json
import os
import queue
import threading
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import case, func

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureChunk, CaptureMission
from src.logging import get_logger
from src.schemas.topology import (
    CytoscapeEdge,
    CytoscapeElements,
    CytoscapeNode,
    NetworkEdgeData,
    NetworkNodeData,
    SessionStats,
    TopologyResponse,
)
from src.services import capture_audit, chunk_ingest, mission_service

# safe_component is chunk_ingest's path-sanitizer (defensive filesystem
# component building) — the persisted topology lives INSIDE the mission's
# chunk directory, so it must use the exact same sanitization.
from src.services.chunk_ingest import safe_component
from src.services.device_classifier import (
    DeviceProfile,
    IpBehavior,
    accumulate_packet,
    profile_behaviors,
)
from src.services.hostnames import (
    IpHostnameEvidence,
    evidence_fingerprint,
    fold_hints,
)
from src.services.parser import RawPacket, parse_pcap_bytes
from src.services.topology import node_extra_fields

log = get_logger("mission_live")


# ── Per-mission graph state (the ONE merged growing graph) ─────────────


@dataclass
class MissionGraphState:
    """Incremental aggregate behind the mission's merged topology.

    Mirrors build_topology's aggregation (services/topology.py) plus the
    classifier's per-IP behavior, so both paths produce the same graph
    for the same packets — but folded packet-by-packet instead of
    re-collected from a full packet list (mission captures never end
    while running, so the packet list must not be retained).
    """

    mission_id: str
    node_packets: dict[str, int] = field(default_factory=dict)
    node_bytes: dict[str, int] = field(default_factory=dict)
    node_protocols: dict[str, set[str]] = field(default_factory=dict)
    # (src, dst) normalized min/max pair → {"packets", "bytes", "protocols"}
    edge_data: dict[tuple[str, str], dict] = field(default_factory=dict)
    protocol_counts: dict[str, int] = field(default_factory=dict)
    # Per-IP behavior for the device classifier (accumulate_packet).
    behaviors: dict[str, IpBehavior] = field(default_factory=dict)
    # Per-IP hostname evidence (issue #49 M1) — hints folded per packet
    # exactly like behaviors, so a re-derived graph is identical to a
    # session build over the same packets.
    hostnames: dict[str, IpHostnameEvidence] = field(default_factory=dict)
    total_packets: int = 0
    total_bytes: int = 0
    min_ts: float | None = None
    max_ts: float | None = None


def apply_packets(
    state: MissionGraphState, packets: list[RawPacket]
) -> tuple[set[str], set[tuple[str, str]]]:
    """Fold parsed packets into the aggregate; return the ids of every
    node and edge whose data changed (the SSE delta payload)."""
    touched_nodes: set[str] = set()
    touched_edges: set[tuple[str, str]] = set()
    for pkt in packets:
        for ip in (pkt.src_ip, pkt.dst_ip):
            state.node_packets[ip] = state.node_packets.get(ip, 0) + 1
            state.node_bytes[ip] = state.node_bytes.get(ip, 0) + pkt.length
            state.node_protocols.setdefault(ip, set()).add(pkt.protocol)
            touched_nodes.add(ip)
        state.total_packets += 1
        state.total_bytes += pkt.length
        # Edge stats (normalize direction: smaller IP first); self-traffic
        # is skipped exactly like build_topology — the node's packet counts
        # already show it, and a self-loop arrow renders terribly.
        if pkt.src_ip != pkt.dst_ip:
            pair = (min(pkt.src_ip, pkt.dst_ip), max(pkt.src_ip, pkt.dst_ip))
            edge = state.edge_data.get(pair)
            if edge is None:
                edge = state.edge_data[pair] = {
                    "packets": 0,
                    "bytes": 0,
                    "protocols": set(),
                }
            edge["packets"] += 1
            edge["bytes"] += pkt.length
            edge["protocols"].add(pkt.protocol)
            touched_edges.add(pair)
            # Protocol stats count NON-self-traffic packets only: build_topology
            # skips the self-traffic packet BEFORE its protocol counter
            # (topology.py's `continue` path), so the streamed fold must too
            # (2026-12-13 parity review, issue #17 follow-up).
            state.protocol_counts[pkt.protocol] = (
                state.protocol_counts.get(pkt.protocol, 0) + 1
            )
        ts = float(pkt.timestamp)
        state.min_ts = ts if state.min_ts is None else min(state.min_ts, ts)
        state.max_ts = ts if state.max_ts is None else max(state.max_ts, ts)
        accumulate_packet(state.behaviors, pkt)
        # Fold the packet's hostname hints (issue #49 M1) and re-report
        # every REAL node whose SERIALIZED evidence changed — the SSE
        # delta must re-send that node so the live graph's evidence stays
        # consistent with a from-scratch session build. The fingerprint
        # covers the whole serializeable evidence (ranked trail + the
        # vendor class), not just the best candidate: a new weaker
        # candidate or a source/confidence change on an existing entry
        # must re-report the node too. Hint targets that are not packet
        # endpoints have no node yet; their evidence is stored and
        # surfaces when the IP starts talking.
        before = {
            target: evidence_fingerprint(state.hostnames.get(target))
            for target in {hint[2] for hint in pkt.name_hints}
        }
        fold_hints(state.hostnames, pkt.name_hints)
        touched_nodes.update(
            hint[2]
            for hint in pkt.name_hints
            if hint[2] in state.node_packets
            and evidence_fingerprint(state.hostnames.get(hint[2]))
            != before[hint[2]]
        )
    return touched_nodes, touched_edges


def _classification(
    state: MissionGraphState,
) -> dict[str, DeviceProfile]:
    """Fresh per-IP device profiles for the CURRENT behavior state.

    ttl_values stay in FIRST-SEEN packet order (no sort): classify_all —
    the engine build_topology runs over the packet list — counts the
    majority TTL over packet-order lists, so the first-seen value wins
    Counter ties; sorting here made a tied 128/64 host classify
    differently between this path and the session engine (2026-12-13
    parity review, issue #17 follow-up). Determinism does not need the
    sort: chunks apply in (agent_cn, seq) order, the crash rebuild
    re-folds the same order, and the finalize fold walks the merged file
    — so each path always replays its own ttl sequence identically, the
    same first-seen semantics classify_all gives build_topology.
    """
    return profile_behaviors(state.behaviors, state.hostnames)


def _node_element(state: MissionGraphState, ip: str, profiles: dict) -> CytoscapeNode:
    profile = profiles.get(ip)
    return CytoscapeNode(
        data=NetworkNodeData(
            id=ip,
            label=ip,
            type=profile.device_type if profile else "unknown",
            totalPackets=state.node_packets[ip],
            totalBytes=state.node_bytes[ip],
            protocols=sorted(state.node_protocols[ip]),
            **node_extra_fields(ip, profiles, state.hostnames),
        )
    )


def _edge_element(state: MissionGraphState, src: str, dst: str) -> CytoscapeEdge:
    edge = state.edge_data[(src, dst)]
    return CytoscapeEdge(
        data=NetworkEdgeData(
            id=f"{src}-{dst}",
            source=src,
            target=dst,
            weight=edge["packets"],
            protocols=sorted(edge["protocols"]),
            totalBytes=edge["bytes"],
            totalPackets=edge["packets"],
        )
    )


def topology_elements(state: MissionGraphState) -> dict:
    """Cytoscape elements dict, nodes and edges both id-sorted (the merge
    order of agents must never leak into the rendered element order)."""
    profiles = _classification(state)
    nodes = [
        _node_element(state, ip, profiles) for ip in sorted(state.node_packets)
    ]
    edges = [_edge_element(state, *pair) for pair in sorted(state.edge_data)]
    return CytoscapeElements(nodes=nodes, edges=edges).model_dump()


def topology_stats(state: MissionGraphState) -> dict:
    """SessionStats-shaped dict — same semantics as build_topology."""
    if state.min_ts is None or state.max_ts is None:
        stats = SessionStats(
            totalPackets=0,
            totalBytes=0,
            uniqueHosts=0,
            protocols={},
            duration=0.0,
            startTime="",
            endTime="",
        )
    else:
        stats = SessionStats(
            totalPackets=state.total_packets,
            totalBytes=state.total_bytes,
            uniqueHosts=len(state.node_packets),
            protocols=dict(
                # (-count, name): a TOTAL order, so the dict is identical
                # no matter which order packets were folded in (build_topology
                # tie-breaks by first-seen packet order instead; ties here are
                # name-ordered for cross-restart determinism).
                sorted(state.protocol_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            duration=round(state.max_ts - state.min_ts, 3),
            startTime=datetime.fromtimestamp(state.min_ts, tz=UTC).isoformat(),
            endTime=datetime.fromtimestamp(state.max_ts, tz=UTC).isoformat(),
        )
    return stats.model_dump()


def topology_document(state: MissionGraphState, mission_id: str) -> dict:
    """Full TopologyResponse-shaped dict (the snapshot payload's
    topology field — drop-in compatible with GET /sessions/{id}/topology)."""
    return TopologyResponse(
        sessionId=mission_id,
        filename="",
        elements=CytoscapeElements(**topology_elements(state)),
        stats=SessionStats(**topology_stats(state)),
    ).model_dump()


# ── Chunk parse (decompress + engine path) ─────────────────────────────


def _chunk_packets(agent_cn: str, seq: int, mission_id: str) -> list[RawPacket]:
    """Decompress one stored chunk and parse it with the session topology
    engine (parse_pcap_bytes). Empty list on ANY failure — the caller
    decides whether that is a first-apply audit event or a silent skip on
    a deterministic rebuild (the outcome must be identical either way)."""
    path = chunk_ingest.chunk_file_path(mission_id, agent_cn, seq)
    try:
        raw = gzip.decompress(path.read_bytes())
        return parse_pcap_bytes(raw)
    except Exception as exc:
        log.error(
            "chunk %s/%s seq %d unparseable (%s) — folding it in as empty",
            mission_id,
            agent_cn,
            seq,
            exc,
        )
        return []


# ── In-memory state registry (per process; re-derivable from chunks) ───

_states_guard = threading.Lock()
_states: dict[str, MissionGraphState] = {}
_locks_guard = threading.Lock()
_mission_locks: dict[str, threading.RLock] = {}


def _mission_lock(mission_id: str) -> threading.RLock:
    """Per-mission reentrant lock: serializes apply/snapshot/rebuild for
    one mission without blocking other missions."""
    with _locks_guard:
        lock = _mission_locks.get(mission_id)
        if lock is None:
            lock = threading.RLock()
            _mission_locks[mission_id] = lock
        return lock


def _drop_state(mission_id: str) -> None:
    """Forget the in-memory aggregate — the next access re-derives it
    deterministically from the applied chunk files."""
    with _states_guard:
        _states.pop(mission_id, None)


def _rebuild_state(mission_id: str) -> MissionGraphState:
    """Deterministic recovery path: re-fold every APPLIED chunk in
    (agent_cn, seq) order. Same bytes + same order as the incremental
    feed (modulo packet fold order, which the aggregation and the
    ttl-sort in _classification make irrelevant) → identical graph."""
    state = MissionGraphState(mission_id=mission_id)
    with SessionLocal() as db:
        rows = (
            db.query(CaptureChunk.agent_cn, CaptureChunk.seq)
            .filter(
                CaptureChunk.mission_id == mission_id,
                CaptureChunk.applied == 1,
            )
            .order_by(CaptureChunk.agent_cn.asc(), CaptureChunk.seq.asc())
            .all()
        )
    for agent_cn, seq in rows:
        apply_packets(state, _chunk_packets(agent_cn, seq, mission_id))
    return state


def _ensure_state(mission_id: str) -> tuple[MissionGraphState, bool]:
    """The live aggregate for a mission, rebuilding it from the applied
    chunks when absent (restart recovery). Caller holds the mission lock.
    Returns (state, rebuilt)."""
    with _states_guard:
        state = _states.get(mission_id)
    if state is not None:
        return state, False
    state = _rebuild_state(mission_id)
    with _states_guard:
        _states[mission_id] = state
    return state, True


def reset_live_state() -> None:
    """Drop all in-memory graph state + queued applies (tests, and the
    recovery test's 'server restart' simulation)."""
    with _states_guard:
        _states.clear()
    with _enqueued_lock:
        _enqueued.clear()
    while True:
        try:
            _apply_queue.get_nowait()
        except queue.Empty:
            break


# ── Persisted merged graph (restart serves without re-parsing) ─────────


def mission_topology_path(mission_id: str) -> Path:
    """Persisted merged graph for one mission, next to its chunks:
    {capture_chunks_dir}/{mission_id}/topology.json"""
    return settings.capture_chunks_dir / safe_component(mission_id) / "topology.json"


def _applied_fingerprint(db, mission_id: str) -> dict:
    """Cheap fingerprint of the applied chunk set: a persisted file is
    only served when it provably matches the DB (a crash between the DB
    commit and the file write must never serve stale state)."""
    row = (
        db.query(
            func.count(CaptureChunk.id),
            func.coalesce(func.max(CaptureChunk.id), 0),
            func.coalesce(func.sum(CaptureChunk.size_bytes), 0),
        )
        .filter(
            CaptureChunk.mission_id == mission_id,
            CaptureChunk.applied == 1,
        )
        .one()
    )
    return {
        "applied_count": int(row[0]),
        "applied_max_id": int(row[1]),
        "applied_size_bytes": int(row[2]),
    }


def _persist_topology(db, mission_id: str, state: MissionGraphState) -> None:
    """Write the merged graph durably (temp + fsync + atomic replace,
    same convention as chunk_ingest._write_chunk_file) with the applied
    fingerprint for staleness detection."""
    path = mission_topology_path(mission_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "mission_id": mission_id,
        "meta": _applied_fingerprint(db, mission_id),
        "topology": topology_document(state, mission_id),
    }
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(doc, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def _load_persisted_topology(mission_id: str) -> dict | None:
    """The persisted merged graph, ONLY when it matches the DB's applied
    fingerprint (else None → caller re-derives from chunks)."""
    path = mission_topology_path(mission_id)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("mission_id") != mission_id:
        return None
    meta = doc.get("meta")
    topology = doc.get("topology")
    if not isinstance(meta, dict) or not isinstance(topology, dict):
        return None
    with SessionLocal() as db:
        if meta != _applied_fingerprint(db, mission_id):
            log.warning(
                "persisted topology for mission %s is stale; re-deriving from chunks",
                mission_id,
            )
            return None
    return topology


# ── Apply loop (strict seq per agent, idempotent) ──────────────────────


@dataclass(frozen=True)
class ApplyOutcome:
    """Result of one apply_mission_chunks() scan."""

    applied: int = 0  # chunks newly folded in
    stalled: bool = False  # unapplied chunks exist but the next seq is a gap
    parse_errors: int = 0  # applied but unparseable (marked applied, audited)


def _next_needed_seq(db, mission_id: str, agent_cn: str) -> int:
    """The next seq this agent must contribute: applied chunks always
    form the contiguous prefix 0..k-1, so k = max(applied seq) + 1."""
    row = (
        db.query(func.max(CaptureChunk.seq))
        .filter(
            CaptureChunk.mission_id == mission_id,
            CaptureChunk.agent_cn == agent_cn,
            CaptureChunk.applied == 1,
        )
        .one()
    )
    return int(row[0]) + 1 if row[0] is not None else 0


def _next_applicable(db, mission_id: str) -> tuple[str, int] | None:
    """The (agent_cn, seq) of the next applicable chunk: per agent, the
    row sitting exactly at that agent's next-needed seq — or None when
    every agent is gap-stalled (or has nothing unapplied)."""
    agents = [
        row[0]
        for row in db.query(CaptureChunk.agent_cn)
        .filter(CaptureChunk.mission_id == mission_id, CaptureChunk.applied == 0)
        .distinct()
        .all()
    ]
    for agent_cn in sorted(agents):
        needed = _next_needed_seq(db, mission_id, agent_cn)
        row = (
            db.query(CaptureChunk.seq)
            .filter(
                CaptureChunk.mission_id == mission_id,
                CaptureChunk.agent_cn == agent_cn,
                CaptureChunk.seq == needed,
                CaptureChunk.applied == 0,
            )
            .first()
        )
        if row is not None:
            return agent_cn, int(row[0])
    return None


def _unapplied_count(db, mission_id: str) -> int:
    return (
        db.query(func.count(CaptureChunk.id))
        .filter(CaptureChunk.mission_id == mission_id, CaptureChunk.applied == 0)
        .scalar()
        or 0
    )


def apply_mission_chunks(mission_id: str) -> ApplyOutcome:
    """Apply every chunk whose seq is now contiguous per agent, strictly
    in seq order (PROTOCOL.md §4). Idempotent and crash-safe; safe to run
    concurrently with itself (per-mission lock serializes; the guarded
    applied=0→1 UPDATE is the final authority).

    When the in-memory aggregate is missing it is re-derived from the
    applied chunks first (deterministic recovery) — but ONLY when there
    is something to apply, so a mere reconnect/restart with no new chunks
    serves the persisted graph without re-parsing anything.
    """
    applied = 0
    parse_errors = 0
    with _mission_lock(mission_id):
        while True:
            with SessionLocal() as db:
                candidate = _next_applicable(db, mission_id)
            if candidate is None:
                with SessionLocal() as db:
                    stalled = _unapplied_count(db, mission_id) > 0
                break
            agent_cn, seq = candidate
            outcome = _apply_one(mission_id, agent_cn, seq)
            if outcome is None:  # lost the race — re-scan from the top
                continue
            packets, error = outcome
            applied += 1
            if error is not None:
                parse_errors += 1
            try:
                state, rebuilt = _ensure_state(mission_id)
                if not rebuilt:
                    touched_nodes, touched_edges = apply_packets(state, packets)
                    with SessionLocal() as db:
                        _persist_topology(db, mission_id, state)
                    _publish_delta(
                        mission_id, agent_cn, seq, touched_nodes, touched_edges
                    )
                else:
                    # The rebuild already folded this chunk in; subscribers
                    # get a full snapshot instead of a fake delta.
                    with SessionLocal() as db:
                        _persist_topology(db, mission_id, state)
                    _publish_snapshot(mission_id)
            except Exception:
                # The chunk IS applied (DB committed); any failure past
                # that must never wedge the loop — drop the memory state
                # so the next access re-derives it from the chunk files.
                _drop_state(mission_id)
                log.exception(
                    "post-apply state update failed for mission %s (agent %s, "
                    "seq %d); state will be re-derived",
                    mission_id,
                    agent_cn,
                    seq,
                )
    return ApplyOutcome(applied=applied, stalled=stalled, parse_errors=parse_errors)


def _apply_one(
    mission_id: str, agent_cn: str, seq: int
) -> tuple[list[RawPacket], str | None] | None:
    """Fold-in candidate chunk number one: parse (pure), then the guarded
    DB flip (applied 0→1 + uncompressed bundled_bytes, one commit), and
    audit a parse failure. Returns (packets, parse_error) or None when
    another applier won the flip.

    The DB commit precedes every state update: a crash between commit and
    merge leaves an applied marker whose data the deterministic rebuild
    (or the next parse) picks up — never a double-count."""
    packets: list[RawPacket] = []
    error: str | None = None
    uncompressed = 0
    try:
        raw = gzip.decompress(
            chunk_ingest.chunk_file_path(mission_id, agent_cn, seq).read_bytes()
        )
        uncompressed = len(raw)
        packets = parse_pcap_bytes(raw)
    except Exception as exc:
        # Already-acked bytes that cannot be parsed (disk corruption, a
        # hostile "gzip of garbage"): folding in an EMPTY chunk keeps the
        # seq prefix moving (a stuck prefix would block every later chunk
        # of this agent forever); the audit row preserves the evidence.
        error = str(exc)
        log.error(
            "chunk %s/%s seq %d failed to parse (%s); applying as empty",
            mission_id,
            agent_cn,
            seq,
            exc,
        )
    with SessionLocal() as db:
        claimed = (
            db.query(CaptureChunk)
            .filter(
                CaptureChunk.mission_id == mission_id,
                CaptureChunk.agent_cn == agent_cn,
                CaptureChunk.seq == seq,
                CaptureChunk.applied == 0,
            )
            .update({"applied": 1})
        )
        if claimed != 1:
            db.rollback()
            return None
        db.query(CaptureMission).filter(CaptureMission.id == mission_id).update(
            {"bundled_bytes": CaptureMission.bundled_bytes + uncompressed}
        )
        if error is not None:
            capture_audit.record_audit(
                db,
                "chunk_apply_failed",
                mission_id=mission_id,
                agent_cn=agent_cn,
                detail={"seq": seq, "reason": error[:200]},
            )
        db.commit()
    return packets, error


# ── Mission counters (per-event payload) ───────────────────────────────

_ZERO_COUNTERS = {
    "chunks_stored": 0,
    "chunks_applied": 0,
    "chunk_bytes": 0,
    "bundled_bytes": 0,
}


def mission_counters(db, mission: CaptureMission) -> dict:
    """NV-side mission counters for SSE events: stored vs applied chunks,
    compressed chunk bytes on disk, and the UNCOMPRESSED bundled pcap
    size (the protocol size-cap metric, filled by the apply loop)."""
    row = (
        db.query(
            func.count(CaptureChunk.id),
            func.coalesce(
                func.sum(case((CaptureChunk.applied == 1, 1), else_=0)), 0
            ),
            func.coalesce(func.sum(CaptureChunk.size_bytes), 0),
        )
        .filter(CaptureChunk.mission_id == mission.id)
        .one()
    )
    return {
        "chunks_stored": int(row[0]),
        "chunks_applied": int(row[1]),
        "chunk_bytes": int(row[2]),
        "bundled_bytes": int(mission.bundled_bytes or 0),
    }


def _counters_now(mission_id: str) -> dict:
    with SessionLocal() as db:
        mission = db.get(CaptureMission, mission_id)
        return mission_counters(db, mission) if mission else dict(_ZERO_COUNTERS)


def _mission_brief(mission: CaptureMission | None, mission_id: str) -> dict:
    if mission is None:  # row vanished mid-stream (no delete path in v1)
        return {
            "id": mission_id,
            "state": "failed",
            "started_at": None,
            "ended_at": None,
            "bundled_bytes": 0,
            "session_id": None,
        }
    return {
        "id": mission.id,
        "state": mission.state,
        "started_at": (
            mission.started_at.isoformat() if mission.started_at else None
        ),
        "ended_at": mission.ended_at.isoformat() if mission.ended_at else None,
        "bundled_bytes": int(mission.bundled_bytes or 0),
        # Slice 4: set once the mission finalized into a standard session —
        # the FE branch navigates mission -> session through it.
        "session_id": mission.session_id,
    }


def mission_snapshot(mission_id: str) -> dict:
    """The CURRENT full live state of one mission: mission brief, merged
    topology (TopologyResponse shape) and counters. Serving order:
    warm in-memory aggregate → verified persisted file (no re-parsing
    after a chunk-less restart) → deterministic re-derivation from the
    applied chunks."""
    with _mission_lock(mission_id):
        with SessionLocal() as db:
            mission = db.get(CaptureMission, mission_id)
            with _states_guard:
                state = _states.get(mission_id)
            if state is None:
                topology = _load_persisted_topology(mission_id)
                if topology is None:
                    state, _ = _ensure_state(mission_id)
                    topology = topology_document(state, mission_id)
            else:
                topology = topology_document(state, mission_id)
            return {
                "mission": _mission_brief(mission, mission_id),
                "topology": topology,
                "counters": (
                    mission_counters(db, mission)
                    if mission
                    else dict(_ZERO_COUNTERS)
                ),
            }


# ── Event hub (thread-safe fan-out to per-subscriber asyncio queues) ───


@dataclass
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    events: asyncio.Queue


_subs_guard = threading.Lock()
_subscribers: dict[str, list[_Subscriber]] = {}


def subscribe(mission_id: str) -> _Subscriber:
    """Register an SSE consumer on the CALLING loop (the generator's)."""
    sub = _Subscriber(loop=asyncio.get_running_loop(), events=asyncio.Queue())
    with _subs_guard:
        _subscribers.setdefault(mission_id, []).append(sub)
    return sub


def unsubscribe(mission_id: str, sub: _Subscriber) -> None:
    with _subs_guard:
        subs = _subscribers.get(mission_id)
        if subs is None:
            return
        try:
            subs.remove(sub)
        except ValueError:
            pass
        if not subs:
            _subscribers.pop(mission_id, None)


def _publish(mission_id: str, event: dict) -> None:
    """Fan an event out to every live subscriber. Thread-safe (callers
    live on the dialer loop, the apply worker and sync routes); delivery
    is loop.call_soon_threadsafe onto each subscriber's own loop. Never
    raises — a broken subscriber is dropped, never propagated."""
    with _subs_guard:
        subs = list(_subscribers.get(mission_id, ()))
    for sub in subs:
        try:
            sub.loop.call_soon_threadsafe(sub.events.put_nowait, dict(event))
        except RuntimeError:
            # Subscriber's loop already closed (client gone) — drop it.
            with _subs_guard:
                current = _subscribers.get(mission_id)
                if current is not None:
                    try:
                        current.remove(sub)
                    except ValueError:
                        pass


def publish_status(mission_id: str, state: str, detail: str | None = None) -> None:
    """A mission state change (dialer handlers call this after commit)."""
    event = {"kind": "status", "state": state}
    if detail:
        event["detail"] = str(detail)
    _publish(mission_id, event)


def _publish_delta(
    mission_id: str,
    agent_cn: str,
    seq: int,
    touched_nodes: set[str],
    touched_edges: set[tuple[str, str]],
) -> None:
    """New/updated elements after one applied chunk (small payload — the
    FE merges by element id)."""
    state = _states.get(mission_id)
    if state is None:  # cannot happen on the feed path; fall back to a
        # full snapshot event rather than a payload-less one
        _publish_snapshot(mission_id)
        return
    types = _classification(state)
    nodes = [_node_element(state, ip, types) for ip in sorted(touched_nodes)]
    edges = [_edge_element(state, *pair) for pair in sorted(touched_edges)]
    _publish(
        mission_id,
        {
            "kind": "delta",
            "seq": seq,
            "agent_cn": agent_cn,
            "elements": CytoscapeElements(nodes=nodes, edges=edges).model_dump(),
            "stats": topology_stats(state),
            "counters": _counters_now(mission_id),
        },
    )


def _publish_snapshot(mission_id: str) -> None:
    """Full-state event (used when the aggregate was re-derived instead
    of fed incrementally)."""
    try:
        snapshot = mission_snapshot(mission_id)
    except Exception:
        log.exception("snapshot build failed for mission %s", mission_id)
        return
    _publish(mission_id, {"kind": "snapshot", **snapshot})


# ── Apply worker (single daemon thread; coalesced per mission) ─────────

_apply_queue: queue.Queue[str] = queue.Queue()
_enqueued: set[str] = set()
_enqueued_lock = threading.Lock()
_worker_lock = threading.Lock()
_worker_thread: threading.Thread | None = None


def schedule_apply(mission_id: str) -> None:
    """Fire-and-forget enqueue of one apply scan for a mission (called
    from the dialer after a chunk is acked). Multiple wake-ups for the
    same mission coalesce into one scan; a scan that runs while a new
    chunk lands re-enqueues itself afterwards. Never raises, never
    blocks the caller's loop."""
    global _worker_thread
    try:
        with _enqueued_lock:
            if mission_id in _enqueued:
                return
            _enqueued.add(mission_id)
        with _worker_lock:
            if _worker_thread is None or not _worker_thread.is_alive():
                _worker_thread = threading.Thread(
                    target=_worker_loop, name="mission-apply", daemon=True
                )
                _worker_thread.start()
        _apply_queue.put(mission_id)
    except Exception:
        log.exception("scheduling apply for mission %s failed", mission_id)


def _worker_loop() -> None:
    while True:
        mission_id = _apply_queue.get()
        with _enqueued_lock:
            _enqueued.discard(mission_id)
        try:
            apply_mission_chunks(mission_id)
        except Exception:
            # The chunk data is safe on disk; the next stored chunk (or
            # an SSE connect drain) re-scans and resumes the prefix.
            log.exception("apply scan failed for mission %s", mission_id)


# ── SSE stream ─────────────────────────────────────────────────────────


def _sse(event: str | None, data: dict | None = None) -> str:
    """One Server-Sent Event frame (or a bare comment when event=None)."""
    if event is None:
        return ": keepalive\n\n"
    payload = json.dumps(data, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


async def event_stream(mission_id: str) -> AsyncIterator[str]:
    """The SSE body for GET /api/capture/missions/{id}/stream.

    On connect: a coalesced drain of stored-but-unapplied chunks (also
    the restart recovery path), then ONE snapshot event with the current
    full topology. Then delta events as chunks are applied, status events
    on mission state changes, a keepalive comment when idle, and a clean
    close after the final snapshot once the mission goes terminal."""
    sub = subscribe(mission_id)
    try:
        keepalive = max(0.05, float(settings.capture_sse_keepalive_sec))
        await asyncio.to_thread(apply_mission_chunks, mission_id)
        snapshot = await asyncio.to_thread(mission_snapshot, mission_id)
        yield _sse("snapshot", snapshot)
        if snapshot["mission"]["state"] in mission_service.TERMINAL_TASK_STATES:
            yield _sse(
                "status",
                {"state": snapshot["mission"]["state"]},
            )
            return
        while True:
            try:
                event = await asyncio.wait_for(sub.events.get(), timeout=keepalive)
            except TimeoutError:
                yield _sse(None)
                continue
            kind = event.get("kind")
            if kind == "delta":
                yield _sse("delta", {k: v for k, v in event.items() if k != "kind"})
            elif kind == "status":
                state = str(event.get("state"))
                yield _sse(
                    "status",
                    {k: v for k, v in event.items() if k != "kind"},
                )
                if state in mission_service.TERMINAL_TASK_STATES:
                    # Late chunks are common around the terminal transition
                    # (§3 graceful stop flushes buffered chunks AFTER the
                    # stop): drain once more, then close with a final
                    # snapshot of the complete state.
                    await asyncio.to_thread(apply_mission_chunks, mission_id)
                    final = await asyncio.to_thread(mission_snapshot, mission_id)
                    yield _sse("snapshot", final)
                    return
            elif kind == "snapshot":
                yield _sse("snapshot", {
                    k: v for k, v in event.items() if k != "kind"
                })
    finally:
        unsubscribe(mission_id, sub)
