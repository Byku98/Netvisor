"""Mission lifecycle (slice 4): finalization, orphan sweep, retention.

Three concerns, one module — they share the mission/chunk data model and
must stay consistent with each other:

**Finalization** (design decision #6: a finished capture becomes a STANDARD
pcap session through the EXISTING pipeline): when every task of a mission
is terminal, the stored chunks are assembled in strict seq order per agent
(chunk files live at {capture_chunks_dir}/{mission_id}/{agent_cn}/
{seq:08d}.pcap.gz, PROTOCOL.md §4), merged across agents with the same
chronological multi-PCAP merge the upload route uses (services/pcap_merge:
mergecap, scapy fallback), and turned into a session via the standard
creation path — parse (services.parser), topology (services.topology),
content-addressed blob (services.pcap_store), a row in the sessions table.
The whole assembly is STREAMED (issue #17): chunks decompress to temp
files, the merge writes a temp file inside the pcap store, the merged
file is hashed, parsed and aggregate-built by streaming, and then
atomically renamed onto its content-addressed blob path — no full-size
capture is ever held in RAM (the pre-streaming pipeline read the whole
merged file and built the whole packet list, which OOM-killed the
finalize pod on large multi-host missions).
The session is therefore browsable with ALL existing tooling (packet
table, filters, AI) for free; sessions.capture_meta carries the mission
provenance (mission id, reason, owner, agent hosts, filters, counters).
The mission row stores the linkage (session_id + finalized_at) — that pair
is the idempotency anchor: a repeat mission_complete, a re-run sweep or a
finalize retry can never create a second session. Partial data finalizes
too (orphans/drops): a mission with FEWER chunks than the agent reported
sent still becomes a session from what NV has, with the shortfall audited
(never blocked) — the agent will NOT resume it (PROTOCOL.md §5) and frees
its buffer after orphan_buffer_seconds.

**Orphan sweep** (the B4 debt, PROTOCOL.md §5): a task stuck in
starting/running/stopping is marked ORPHANED when any of the sweep's
stale criteria holds (connectivity-independent criteria included, so an
agent that restarted mid-mission — alive, online, but no longer aware of
the mission — can no longer strand it): the agent connection is down
(status != "online", or no frames for longer than
capture_orphan_threshold_sec, default 300 s — matched to the agent's
orphan_buffer_seconds retention, so NV never finalizes while the agent
might still re-deliver buffered chunks), OR the mission's capture window
has been over beyond the threshold with no completion report, OR a stop
request has gone unconfirmed for longer than the threshold. The
transition is audited and the mission finalizes from the chunks already
delivered. Implemented as a periodic sweep (cheap DB query over active
tasks joined to agent connection state) — never a per-frame check. The
sweep also HEALS stranded aggregates: a mission whose tasks all turned
terminal while its stored state never followed is invisible to both the
task-driven criteria (no orphanable task left) and the terminal-state
retry scan (state not terminal), so the sweep re-settles it
# NOTE: this settle runs OUTSIDE dialer's _MISSION_STATE_LOCK (see the
# lock rationale there). Safe without serializing: the heal predicate
# guarantees every task already reads TERMINAL, terminal task states
# are immutable, so both writers compute identical aggregates, and
# finalize's claim (finalized_at IS NULL) is idempotent.
(mission_service.settle_mission) and finalizes it through the same
retry path. The sweeper thread is owned by the dialer thread lifecycle
and disabled via NETVISOR_CAPTURE_ORPHAN_SWEEP_ENABLED=false (tests
drive the sweep directly).

**Retention** (capture_retention_days, 0 = infinite): follows the existing
startup-cleanup pattern (cleanup_expired_sessions). Once a mission is
finalized its session exists in pcapstore — the durable capture — so the
raw chunk artifacts become removable: the .pcap.gz files and the emptied
per-agent directories are unlinked, while topology.json, the capture_chunks
rows (provenance + counters for the UI) and the mission/audit rows are
kept (missions/audit are never retention-deleted in v1; audit is
append-only). Keeping the rows ALSO keeps the persisted live-graph
fingerprint (_applied_fingerprint) consistent, so the mission's final
SSE/live view keeps serving the real merged graph instead of degrading to
an empty one.

DB discipline mirrors the dialer: every entry point opens its own
short-lived SessionLocal (or accepts the caller's), never shares a session
across threads, and commits where it writes.
"""

import gzip
import hashlib
import re
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session as DbSession

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import (
    CaptureAgent,
    CaptureAudit,
    CaptureChunk,
    CaptureMission,
    CaptureMissionTask,
    User,
)
from src.db.models import (
    Session as SessionModel,
)
from src.logging import get_logger
from src.schemas.topology import CytoscapeElements, SessionStats, TopologyResponse
from src.services import (
    capture_audit,
    chunk_ingest,
    mission_live,
    mission_service,
    pcap_store,
)
from src.services.arm_registry import ARM_REGISTRY
from src.services.chunk_ingest import safe_component
from src.services.mission_protocol import rfc3339_utc
from src.services.parser import iter_pcap
from src.services.pcap_merge import merge_pcaps
from src.services.topology import save_topology_json

log = get_logger("capture_lifecycle")

# Task states the orphan sweep may flip to "orphaned" (the B4 stuck
# states: an offer sent but never answered, a capture whose agent
# connection died mid-run, a stop the agent can no longer confirm).
# "pending" is deliberately excluded: a pending task was never offered —
# the dialer keeps re-connecting for it, and the user can stop it via the
# API (which moves it to "stopping", an orphanable state).
ORPHANABLE_TASK_STATES = (
    "starting",
    "running",
    mission_service.STOPPING_TASK_STATE,
)


def _as_aware_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes (the stored values are UTC — every
    write path uses aware-UTC and the offset is rendered into the string);
    normalize for Python-side comparisons."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)

# Background sweeper cadence (cheap: one indexed query over active tasks
# + one over terminal-unfinalized missions). The orphan THRESHOLD is the
# setting; this interval only bounds detection latency.
SWEEP_INTERVAL_SEC = 15.0
# After a finalize attempt raised, the sweep's retry scan waits this long
# before trying that mission again (event-driven finalize calls from the
# dialer are never throttled). Bounds audit spam for permanently broken
# storage while still self-healing.
FINALIZE_RETRY_BACKOFF_SEC = 600.0


# ── Finalization ───────────────────────────────────────────────────────


@dataclass
class MergedCapture:
    """The assembled capture of one mission (pure build step).

    Everything large lives ON DISK (``merged_path`` — the merged capture
    file, streamed into the pcap store's temp slot) or in the bounded
    per-host aggregate (``state``): no full-size capture is ever held in
    RAM (issue #17).
    """

    mission_id: str
    # "missing" (mission row gone) | "empty" (zero stored chunks) |
    # "unusable" (chunks exist but none decompressed) | "ok"
    outcome: str
    chunk_count: int = 0  # stored chunk rows found
    merged_count: int = 0  # chunk files actually merged
    skipped: list[dict] = field(default_factory=list)  # unreadable chunks
    # Session id for the finalized session — generated up front because it
    # also names the merge temp file (pcap_store.merge_tmp_path); None when
    # there is no capture data (missing/empty/unusable outcomes).
    session_id: str | None = None
    # The merged capture ON DISK (pcap store temp slot). Renamed onto the
    # content-addressed blob path at claim time (atomic, same volume);
    # never read fully into RAM.
    merged_path: Path | None = None
    checksum: str = ""  # sha256 hex of the merged file (streamed, 64 KiB)
    ext: str = ".pcapng"  # ".pcap" single chunk, ".pcapng" merged output
    method: str = ""  # "single" | "mergecap" | "scapy"
    # Streaming topology aggregate (MissionGraphState folded packet by
    # packet with apply_packets — the parity-guarded primitives
    # mission_live uses for the live graph). None when no data.
    state: mission_live.MissionGraphState | None = None

    def discard_temp(self) -> None:
        """Remove the merge temp file. A no-op after a successful claim
        (promotion renamed it onto the blob path); missing_ok keeps the
        cleanup idempotent for every failure path."""
        if self.merged_path is not None:
            self.merged_path.unlink(missing_ok=True)


# Chunk size for streaming reads of the merged capture (sha256) — the
# merged file is hashed block by block, never read_bytes() (issue #17).
_HASH_CHUNK_BYTES = 64 * 1024


def _sha256_file(path: Path) -> str:
    """SHA256 hex of a file, read in 64 KiB chunks (streaming)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_merged_capture(mission_id: str) -> MergedCapture:
    """Assemble the mission's stored chunks into one capture, strictly
    ordered per agent (agent_cn, seq — PROTOCOL.md §4) and merged across
    agents with the upload route's chronological merge.

    STREAMED (issue #17): chunk files that no longer decompress are
    skipped and recorded (the apply loop already folded them in as empty
    and audited them; the merge must not be blocked by one corrupt
    file). The merge/copy output goes straight into the pcap store's
    temp slot, is hashed in 64 KiB blocks, and is parsed as a STREAM
    (services.parser.iter_pcap) folding every packet into a
    MissionGraphState via apply_packets — the same aggregation
    build_topology performs, without ever holding the packet list. With
    a single chunk the decompressed classic pcap is copied as-is (same
    rule as single-file uploads: original bytes, original format).
    Parsing happens here, off the finalize transaction, so the DB claim
    window stays short.
    """
    with SessionLocal() as db:
        exists = db.query(CaptureMission.id).filter_by(id=mission_id).first()
        rows = (
            db.query(CaptureChunk)
            .filter_by(mission_id=mission_id)
            .order_by(CaptureChunk.agent_cn.asc(), CaptureChunk.seq.asc())
            .all()
        )
    if exists is None:
        return MergedCapture(mission_id=mission_id, outcome="missing")
    if not rows:
        return MergedCapture(mission_id=mission_id, outcome="empty")

    skipped: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="nv-finalize-") as tmp_name:
        inputs: list[Path] = []
        for row in rows:
            path = chunk_ingest.chunk_file_path(mission_id, row.agent_cn, row.seq)
            try:
                raw = gzip.decompress(path.read_bytes())
            except Exception as exc:
                skipped.append(
                    {"agent_cn": row.agent_cn, "seq": row.seq, "reason": str(exc)[:200]}
                )
                log.error(
                    "finalize %s: chunk %s/%d unreadable (%s); skipping",
                    mission_id,
                    row.agent_cn,
                    row.seq,
                    exc,
                )
                continue
            temp = Path(tmp_name) / f"{safe_component(row.agent_cn)}-{row.seq:08d}.pcap"
            temp.write_bytes(raw)
            inputs.append(temp)

        if not inputs:
            return MergedCapture(
                mission_id=mission_id,
                outcome="unusable",
                chunk_count=len(rows),
                skipped=skipped,
            )

        # The merged capture is written directly into the pcap store's
        # temp slot (same volume as the final blob, so the claim-time
        # promotion rename stays atomic — the upload route's
        # merge_tmp_path/promote_tmp convention). The freshly generated
        # session id doubles as the temp file's unique name.
        session_id = str(uuid.uuid4())
        merged = pcap_store.merge_tmp_path(session_id)
        try:
            if len(inputs) == 1:
                ext, method = ".pcap", "single"
                shutil.copyfile(inputs[0], merged)
            else:
                ext, method = ".pcapng", merge_pcaps(inputs, merged)

            state = mission_live.MissionGraphState(mission_id=mission_id)
            try:
                for pkt in iter_pcap(merged):
                    mission_live.apply_packets(state, (pkt,))
            except Exception as exc:
                # The merged output must parse; if it does not the
                # finalize is RETRYABLE (not stamped) — audit + raise,
                # the sweep's retry scan (or the next event) tries again
                # after the backoff.
                log.error(
                    "finalize %s: merged capture (%s) failed to parse: %s",
                    mission_id,
                    method,
                    exc,
                )
                raise
        except Exception:
            merged.unlink(missing_ok=True)
            raise

    return MergedCapture(
        mission_id=mission_id,
        outcome="ok",
        chunk_count=len(rows),
        merged_count=len(inputs),
        skipped=skipped,
        session_id=session_id,
        merged_path=merged,
        checksum=_sha256_file(merged),
        ext=ext,
        method=method,
        state=state,
    )


def _topology_from_state(
    state: mission_live.MissionGraphState, session_id: str, filename: str
) -> TopologyResponse:
    """TopologyResponse for the finalized session, rendered from the
    STREAMING aggregate (MissionGraphState + apply_packets + the
    mission_live renderers — the parity-guarded incremental primitives
    behind the live graph; test_matches_session_topology_engine pins them
    to build_topology's output). Same Cytoscape shape and stats semantics
    as build_topology, without holding the packet list (issue #17)."""
    return TopologyResponse(
        sessionId=session_id,
        filename=filename,
        elements=CytoscapeElements(**mission_live.topology_elements(state)),
        stats=SessionStats(**mission_live.topology_stats(state)),
    )


# The suffixes a stored finalized-session filename may end with: the
# "[mission xxxxxxxx]" mission tag (appended only by sessions finalized
# before the tag was dropped from new names — kept so the dedup can peel
# it off stored rows) and/or the "(DD.MM.YYYY[ HH:MM])" dedup date tag.
# Matched best-effort on renamed sessions too — the dedup compares the
# candidate against every peeled variant of a stored name.
_MISSION_TAG_RE = re.compile(r" \[mission [0-9a-f]{8}\]$")
_DATE_TAG_RE = re.compile(r" \(\d{2}\.\d{2}\.\d{4}(?: \d{2}:\d{2})?\)$")


def _session_name_variants(filename: str) -> set[str]:
    """Every name reachable by peeling the generated suffixes (the
    historical mission tag and/or the dedup date tag) off ``filename``,
    including ``filename`` itself — the comparison keys for the same-name
    dedup.

    Testing the candidate against ALL variants (not just the fully peeled
    base) keeps an exact-match collision when the reason itself ends in a
    date-tag-like suffix: "Report (07.12.2026)" peels to "Report", so a
    base-only comparison would let a duplicate bare name through (issue
    #37)."""
    variants = {filename}
    name = filename
    while True:
        stripped = _MISSION_TAG_RE.sub("", name, count=1)
        if stripped != name:
            name = stripped
            variants.add(name)
            continue
        stripped = _DATE_TAG_RE.sub("", name, count=1)
        if stripped != name:
            name = stripped
            variants.add(name)
            continue
        return variants


def _owner_session_filenames(
    db: DbSession, owner_user_id: str, prefix: str
) -> list[str]:
    """Filenames of the owner's EXISTING sessions (uploads included —
    they share the session list with captures) whose name starts with
    ``prefix``: the candidate set for the same-name dedup. The LIKE
    pre-filter autoescapes so reasons containing % or _ behave."""
    rows = (
        db.query(SessionModel.filename)
        .filter(
            SessionModel.user_id == owner_user_id,
            SessionModel.filename.startswith(prefix, autoescape=True),
        )
        .all()
    )
    return [row[0] for row in rows]


def _session_filename(
    reason: str,
    *,
    db: DbSession,
    owner_user_id: str,
    started_at: datetime | None,
) -> str:
    """Display name for the finalized session: the operator's mandatory
    reason alone (the human-meaningful label shown in the session list —
    decision #14). No generated suffix unless the name would collide.

    Same-name dedup against the owner's existing session names (uploads
    included), three escalating steps: bare reason -> reason + the
    mission's start DATE -> reason + the full start timestamp. Step 1
    compares the candidate against every peeled variant of the stored
    names (_session_name_variants peels the historical mission and date
    tags off the stored names — all intermediate forms too), so sessions
    finalized while the "[mission id8]" tag was still appended AND names
    whose reason itself ends in a date-tag-like suffix collide with a
    same-reason new mission; steps 2 and 3 compare the candidate against
    stored names with their historical mission tag peeled. If even the
    timestamped name is taken (two same-reason missions started within
    the same minute — the stamp's granularity; accepted edge) the
    timestamped name is duplicated rather than looping further.
    Whitespace-collapsed, capped at the rename endpoint's 200-char limit."""
    cleaned = " ".join(reason.split())
    existing = _owner_session_filenames(db, owner_user_id, cleaned)
    name = cleaned
    if any(cleaned in _session_name_variants(stored) for stored in existing):
        stamp = started_at if started_at is not None else datetime.now(UTC)
        dated = f"{cleaned} ({stamp:%d.%m.%Y})"
        stamped = f"{cleaned} ({stamp:%d.%m.%Y %H:%M})"
        # Historical mission tags are peeled off the STORED names before
        # the comparison: old-format "... (date) [mission id8]" rows must
        # still collide with a same-reason tagless candidate.
        taken = [_MISSION_TAG_RE.sub("", stored, count=1) for stored in existing]
        if dated not in taken:
            name = dated
        elif stamped not in taken:
            name = stamped
        else:
            # Even the timestamped name exists — duplicate it rather than
            # looping further (accepted same-minute edge).
            name = stamped
    return name[:200]


def finalize_mission(mission_id: str, *, retry: bool = False) -> dict:
    """Finalize a mission whose tasks are ALL terminal: merge its chunks
    into one capture and create a STANDARD session through the existing
    pipeline (pcapstore + sessions row + topology JSON), then store the
    mission_id -> session linkage.

    Idempotent by construction: the guarded
    ``UPDATE capture_missions SET finalized_at=..., session_id=... WHERE
    id=? AND finalized_at IS NULL`` claim is the single authority — the
    loser of the race (a double mission_complete, a concurrent sweep, a
    re-run) rolls back and returns the winner's linkage; a session is
    created exactly once.

    A mission with NO usable capture data (zero stored chunks, or chunks
    that all fail to decompress) finalizes WITHOUT a session (permanent
    condition — retrying cannot produce data): finalized_at is stamped and
    the outcome audited, so the sweep never re-processes it.

    Retryable failures (storage/DB errors, unparseable merge output) do
    NOT stamp anything: the exception propagates to the caller and a later
    event/sweep retry finishes the job. ``retry=True`` (the sweep's
    retry scan) additionally honours the failure backoff.

    Returns {"status": "finalized"|"already"|"missing"|"not_terminal",
    "session_id", "state"}.
    """
    if retry:
        deadline = _finalize_backoff.get(mission_id)
        if deadline is not None and time.monotonic() < deadline:
            return {"status": "backoff", "session_id": None, "state": None}

    # Fast path (the common idempotent re-run): already finalized — and a
    # terminality pre-check so a stray finalize call for a still-live
    # mission never pays for the merge work (the authoritative recheck
    # happens inside the claim transaction).
    with SessionLocal() as db:
        mission = db.get(CaptureMission, mission_id)
        if mission is None:
            return {"status": "missing", "session_id": None, "state": None}
        if mission.finalized_at is not None:
            return {
                "status": "already",
                "session_id": mission.session_id,
                "state": mission.state,
            }
        tasks = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).all()
        if mission_service.compute_mission_state(tasks) not in (
            mission_service.TERMINAL_TASK_STATES
        ):
            return {
                "status": "not_terminal",
                "session_id": None,
                "state": mission.state,
            }

    # Best effort: fold any stored-but-unapplied chunks in first so the
    # live graph and bundled_bytes are complete before the merge.
    try:
        mission_live.apply_mission_chunks(mission_id)
    except Exception:
        log.exception("pre-finalize apply drain failed for mission %s", mission_id)

    try:
        build = _build_merged_capture(mission_id)
        if build.outcome == "missing":
            return {"status": "missing", "session_id": None, "state": None}
        return _claim_and_create_session(mission_id, build)
    except Exception:
        # Retryable failure (storage/DB errors, unparseable merge output):
        # nothing was stamped (the claim is transactional) — back off and
        # audit so the sweep's retry scan can pick the mission up later.
        _finalize_backoff[mission_id] = time.monotonic() + FINALIZE_RETRY_BACKOFF_SEC
        _audit_finalize_failure(mission_id)
        raise


def _claim_and_create_session(mission_id: str, build: MergedCapture) -> dict:
    """The atomic finalize tail: guarded claim + session creation + audit
    in ONE transaction. A lost claim (concurrent finalizer won) rolls
    everything back and reports the winner's linkage; any exception rolls
    the claim back too, so a failed finalize is always retryable.

    The merge temp file is promoted onto its content-addressed blob path
    (atomic rename, same volume) inside the claim window — the same
    write-then-commit shape the upload route uses — and cleaned up on
    every exit: after promotion the rename moved it away (no-op), on a
    lost claim or failure the loser's temp is unlinked.
    """
    now = datetime.now(UTC)
    has_data = build.merged_path is not None
    session_id = build.session_id if has_data else None

    try:
        with SessionLocal() as db:
            mission = db.get(CaptureMission, mission_id)
            if mission is None:
                return {"status": "missing", "session_id": None, "state": None}
            if mission.finalized_at is not None:
                db.rollback()
                return {
                    "status": "already",
                    "session_id": mission.session_id,
                    "state": mission.state,
                }
            # Defense in depth: recompute the aggregate from the tasks in THIS
            # transaction — a finalize call for a still-live mission must never
            # stamp a session mid-capture.
            tasks = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).all()
            aggregate = mission_service.compute_mission_state(tasks)
            if aggregate not in mission_service.TERMINAL_TASK_STATES:
                db.rollback()
                return {"status": "not_terminal", "session_id": None, "state": aggregate}
            # Owner USERNAME for the provenance record (the mission payload's
            # "owner" convention — PROTOCOL.md §3); the row keeps the user id.
            owner = db.get(User, mission.owner_user_id)

            totals = {"total_packets": 0, "total_bytes": 0, "unique_hosts": 0, "duration_sec": 0.0}
            topology_json_path = ""
            capture_meta: dict | None = None
            if has_data:
                # Standard pipeline: content-addressed blob + topology JSON +
                # a sessions row exactly like an upload (same schema, plus the
                # mission provenance in capture_meta). The blob write is the
                # atomic promotion of the streamed merge temp (no re-read of
                # the merged capture — issue #17).
                checksum = build.checksum
                blob_path = pcap_store.promote_tmp(
                    build.merged_path, checksum, ext=build.ext
                )
                filename = _session_filename(
                    mission.reason,
                    db=db,
                    owner_user_id=mission.owner_user_id,
                    # Date shown on a same-name dedup: the capture's own start
                    # (the mission always has created_at as the floor).
                    started_at=mission.started_at or mission.created_at,
                )
                topology = _topology_from_state(
                    build.state, session_id, filename
                )
                topology_json_path = str(save_topology_json(topology, session_id))
                totals = {
                    "total_packets": topology.stats.totalPackets,
                    "total_bytes": topology.stats.totalBytes,
                    "unique_hosts": topology.stats.uniqueHosts,
                    "duration_sec": topology.stats.duration,
                }
                capture_meta = {
                    "mission_id": mission_id,
                    "reason": mission.reason,
                    "owner": owner.username if owner else mission.owner_user_id,
                    "state": aggregate,
                    "agents": sorted({task.agent_cn for task in tasks}),
                    "filters": {task.agent_cn: task.filter_json for task in tasks},
                    "counters": {
                        task.agent_cn: (task.agent_stats or {}) for task in tasks
                    },
                    "bundled_bytes": int(mission.bundled_bytes or 0),
                    "finalized_at": rfc3339_utc(now),
                }
                db.add(
                    SessionModel(
                        id=session_id,
                        user_id=mission.owner_user_id,
                        # Logged-in owner: the mission record IS the claim
                        # (decision #14) — the session never expires.
                        cookie_id=None,
                        expires_at=None,
                        filename=filename,
                        file_checksum=checksum,
                        source_files=[
                            {
                                "name": f"{row.agent_cn}/{row.seq:08d}.pcap.gz",
                                "checksum": row.sha256,
                            }
                            # chunk provenance in merge order
                            for row in _chunk_rows(db, mission_id)
                        ],
                        pcap_path=str(blob_path),
                        topology_json_path=topology_json_path,
                        capture_meta=capture_meta,
                        **totals,
                    )
                )

            update: dict = {"finalized_at": now, "state": aggregate}
            if session_id:
                update["session_id"] = session_id
            claimed = (
                db.query(CaptureMission)
                .filter(
                    CaptureMission.id == mission_id,
                    CaptureMission.finalized_at.is_(None),
                )
                .update(update)
            )
            if claimed != 1:
                # A concurrent finalizer won the claim; discard our build.
                db.rollback()
                fresh = db.query(CaptureMission).filter_by(id=mission_id).first()
                return {
                    "status": "already",
                    "session_id": fresh.session_id if fresh else None,
                    "state": fresh.state if fresh else None,
                }

            capture_audit.record_audit(
                db,
                "mission_finalized",
                mission_id=mission_id,
                detail={
                    "session_id": session_id,
                    "state": aggregate,
                    "chunks_stored": build.chunk_count,
                    "chunks_merged": build.merged_count,
                    "chunks_skipped": build.skipped,
                    "merge_method": build.method,
                    "session": totals,
                },
            )
            db.commit()
    finally:
        # Promotion renamed the temp onto the blob path (no-op there);
        # every other exit removes the loser's/failed attempt's temp.
        build.discard_temp()

    if has_data:
        log.info(
            "mission %s finalized as session %s (%d/%d chunks, %s)",
            mission_id,
            session_id,
            build.merged_count,
            build.chunk_count,
            build.method,
        )
    else:
        log.info(
            "mission %s finalized without a session (%d chunks, none usable)",
            mission_id,
            build.chunk_count,
        )
    return {
        "status": "finalized",
        "session_id": session_id,
        "state": aggregate,
    }


def _chunk_rows(db: DbSession, mission_id: str) -> list[CaptureChunk]:
    """Chunk rows in merge order (agent_cn, seq) for the session's
    source_files provenance."""
    return (
        db.query(CaptureChunk)
        .filter_by(mission_id=mission_id)
        .order_by(CaptureChunk.agent_cn.asc(), CaptureChunk.seq.asc())
        .all()
    )


def _audit_finalize_failure(mission_id: str) -> None:
    """Best-effort audit of a retryable finalize failure (never raises)."""
    try:
        with SessionLocal() as db:
            capture_audit.record_audit(
                db,
                "mission_finalize_failed",
                mission_id=mission_id,
                detail={"retryable": True},
            )
            db.commit()
    except Exception:
        log.exception("finalize-failure audit failed for mission %s", mission_id)


# Per-process finalize failure backoff (the sweep's retry scan only).
_finalize_backoff: dict[str, float] = {}


def finalize_terminal_mission(mission_id: str, *, retry: bool = False) -> str | None:
    """Fire-and-forget wrapper for event handlers: finalize a mission and
    return the created session id (None when the mission was already
    finalized, has no session, or finalize failed — never raises; the
    failure is logged + audited). ``retry=True`` (the orphan sweep's
    retry scan) honours the failure backoff."""
    try:
        outcome = finalize_mission(mission_id, retry=retry)
    except Exception:
        log.exception("finalization failed for mission %s", mission_id)
        return None
    if outcome["status"] == "finalized":
        return outcome.get("session_id")
    if outcome["status"] == "already":
        return outcome.get("session_id")
    return None


# ── Orphan sweep (PROTOCOL.md §5, the B4 debt) ─────────────────────────


def _sweep_finalize_and_publish(mission_id: str, *, retry: bool) -> None:
    """Finalize one sweep-target mission and publish the outcome (the
    state event's detail carries the session id so an open SSE stream
    closes with it). Never raises."""
    session_id = finalize_terminal_mission(mission_id, retry=retry)
    if session_id is None:
        return
    try:
        with SessionLocal() as db:
            mission = db.get(CaptureMission, mission_id)
            state = mission.state if mission else None
        mission_live.publish_status(
            mission_id,
            state or "failed",
            f"finalized as session {session_id}",
        )
    except Exception:
        log.exception("finalize publish failed for mission %s", mission_id)


def _capture_window_over(mission: CaptureMission, cutoff: datetime) -> bool:
    """Sweep criterion (ii): the mission's capture window
    (started_at + requested_duration_sec) ended before ``cutoff`` —
    threshold-length grace past the window end — with no completion
    report from the agent. Conservative on missing data: a mission
    without started_at or requested_duration_sec cannot be evaluated
    and is NEVER swept by this criterion."""
    started = _as_aware_utc(mission.started_at)
    duration = mission.requested_duration_sec
    if started is None or duration is None or duration <= 0:
        return False
    return started + timedelta(seconds=duration) < cutoff


def _stop_request_stale(db: DbSession, task: CaptureMissionTask, cutoff: datetime) -> bool:
    """Sweep criterion (iii): the task's stop request (the
    mission_stop_requested audit row = the moment the task entered
    "stopping") is older than ``cutoff``. The row is MISSION-scoped
    (mission_service.stop_mission records it once with a "hosts" detail
    list, no agent_cn; the per-host stop of issue #32 records one WITH
    agent_cn) — matching by mission_id and taking the LATEST row is the
    timestamp source for every task of the mission, so a later per-host
    stop conservatively extends the grace for the whole mission, and the
    dialer's reconnect re-sends never write another row. Conservative on
    missing data: without the audit row the time in "stopping" cannot be
    measured and the task is NEVER swept by this criterion."""
    row = (
        db.query(CaptureAudit)
        .filter(
            CaptureAudit.mission_id == task.mission_id,
            CaptureAudit.action == "mission_stop_requested",
        )
        .order_by(CaptureAudit.id.desc())
        .first()
    )
    if row is None:
        return False
    ts = _as_aware_utc(row.ts)
    return ts is None or ts < cutoff


def _drop_terminal_arm_tombstones() -> None:
    """Arm-registry hygiene after a sweep pass (issue #16 delta review).

    WHY here: the frame handlers' tails drop a mission's arm-registry
    entry when the mission goes terminal through an agent frame — but a
    mission terminalized PURELY by the sweep (vanished agent -> tasks
    orphaned) never passes through a handler, so its TOMBSTONE (the
    consumed arm phase kept to make re-arming impossible) would linger
    until process shutdown — one per such mission, unbounded on a
    long-lived NV. The background sweeper loop (owned by the dialer
    thread's lifecycle) and every direct run_orphan_sweep() call
    therefore run this cleanup after the pass.

    Cheap and narrow: one batched query over the registry's TOMBSTONED
    mission ids only; entries whose mission state is terminal are
    dropped, ACTIVE arm phases (released=False) are untouched — a live
    arm phase belongs to a mission that can still capture, and its own
    timer/handlers own its lifecycle.
    """
    try:
        tombstone_ids = ARM_REGISTRY.tombstoned_mission_ids()
        if not tombstone_ids:
            return
        with SessionLocal() as db:
            rows = (
                db.query(CaptureMission.id)
                .filter(
                    CaptureMission.id.in_(tombstone_ids),
                    CaptureMission.state.in_(mission_service.TERMINAL_TASK_STATES),
                )
                .all()
            )
        dropped = [row[0] for row in rows]
        for mission_id in dropped:
            ARM_REGISTRY.drop(mission_id)
        if dropped:
            log.info(
                "arm registry: dropped %d terminal tombstone(s) after the sweep",
                len(dropped),
            )
    except Exception:
        # Hygiene must never kill the sweep: the next pass retries.
        log.exception("arm-registry tombstone cleanup failed")


def run_orphan_sweep(db: DbSession | None = None) -> list[dict]:
    """One sweep pass: mark stale active tasks ORPHANED, settle their
    missions, retry unfinalized terminal missions, and finalize/publish.

    A task in starting/running/stopping is stale when ANY of these
    criteria holds:

    1. Agent unreachable (the original criterion): agent row missing
       (deleted agent), status != "online", or last_seen_at older than
       capture_orphan_threshold_sec — the agent cannot confirm anything.
    2. Capture window expired (connectivity-INDEPENDENT): a starting or
       running task whose mission started and whose capture window
       (mission.started_at + mission.requested_duration_sec) ended more
       than capture_orphan_threshold_sec ago with no completion report.
       The agent enforces window_end itself, so an online agent that
       stays silent past the grace is one that no longer KNOWS the
       mission (it restarted) — the live evidence behind this criterion.
       Missions without started_at/requested_duration_sec cannot be
       evaluated and are skipped by this criterion.
    3. Stop never confirmed (connectivity-INDEPENDENT): a stopping task
       whose mission_stop_requested audit row is older than the
       threshold — the agent was told to stop while apparently reachable
       and never confirmed, i.e. it lost/never had the mission. The
       audit row is the timestamp of the moment the task entered
       "stopping"; a stopping task without one cannot be measured and is
       skipped by this criterion.

    Completed/stopped tasks are terminal and never candidates. The
    transition is a guarded UPDATE (WHERE state IN orphanable) so two
    concurrent sweeps can never double-orphan or double-audit a task.

    After settling the touched missions, the sweep also HEALS stranded
    aggregates: a mission whose tasks are ALL terminal while its stored
    state never followed (still pending/running). Neither the criteria
    above (every task terminal, none orphanable) nor the retry scan
    below (state not terminal) can see such a row, so it would never
    finalize and haunt the UI as a zombie. The predicate is narrow (see
    the inline comment), the re-settle is the shared settle_mission, and
    the finalize goes through the retry scan's path (retry=True, backoff
    honoured). Logged as a WARNING — a recovery path must be visible.

    Returns the list of transitions {"mission_id", "agent_cn"} (freshly
    orphaned tasks only). Pass db=None to run on its own session (the
    background sweeper); tests may pass their own session.
    """
    own_db = db is None
    if own_db:
        db = SessionLocal()
    try:
        threshold = max(1, settings.capture_orphan_threshold_sec)
        cutoff = datetime.now(UTC) - timedelta(seconds=threshold)
        candidates = (
            db.query(CaptureMissionTask, CaptureAgent, CaptureMission)
            .outerjoin(CaptureAgent, CaptureAgent.cn == CaptureMissionTask.agent_cn)
            .join(CaptureMission, CaptureMission.id == CaptureMissionTask.mission_id)
            .filter(CaptureMissionTask.state.in_(ORPHANABLE_TASK_STATES))
            .all()
        )
        transitions: list[dict] = []
        for task, agent, mission in candidates:
            last_seen = _as_aware_utc(agent.last_seen_at if agent is not None else None)
            status = agent.status if agent is not None else "missing"
            reason = "agent_unreachable"
            stale = (
                agent is None
                or status != "online"
                or last_seen is None
                or last_seen < cutoff
            )
            if not stale and task.state in ("starting", "running"):
                stale = _capture_window_over(mission, cutoff)
                if stale:
                    reason = "capture_window_expired"
            if not stale and task.state == mission_service.STOPPING_TASK_STATE:
                stale = _stop_request_stale(db, task, cutoff)
                if stale:
                    reason = "stop_unconfirmed"
            if not stale:
                continue
            claimed = (
                db.query(CaptureMissionTask)
                .filter(
                    CaptureMissionTask.id == task.id,
                    CaptureMissionTask.state.in_(ORPHANABLE_TASK_STATES),
                )
                .update({"state": "orphaned"})
            )
            if claimed != 1:
                continue  # another sweep (or an agent frame) won the task
            capture_audit.record_audit(
                db,
                "mission_orphaned",
                mission_id=task.mission_id,
                agent_cn=task.agent_cn,
                detail={
                    "threshold_sec": threshold,
                    "agent_status": status,
                    "last_seen_at": (
                        last_seen.isoformat() if last_seen is not None else None
                    ),
                    "reason": reason,
                },
            )
            transitions.append(
                {"mission_id": task.mission_id, "agent_cn": task.agent_cn}
            )

        # Settle the aggregates of every touched mission + stamp ended_at
        # (shared mission_service.settle_mission).
        touched_missions: dict[str, str] = {}
        for mission_id in dict.fromkeys(t["mission_id"] for t in transitions):
            mission = db.get(CaptureMission, mission_id)
            if mission is None:
                continue
            mission_service.settle_mission(mission)
            touched_missions[mission_id] = mission.state

        # Heal stranded aggregates: a mission whose tasks are ALL
        # terminal while its stored STATE never followed (still
        # pending/running — e.g. a row stranded before the aggregate
        # could settle). Neither the task-driven criteria above (every
        # task terminal, none orphanable) nor the retry scan below
        # (state not terminal) can see it, so it never finalizes and
        # haunts the UI as a zombie. The predicate is deliberately
        # narrow: stored state NON-terminal AND the mission HAS tasks
        # AND every task is terminal — the tasks made progress, the
        # aggregate did not follow. Consequences of each guard:
        #   - a fresh "pending" mission (all tasks "pending") fails the
        #     all-terminal test ("pending" is an active task state), so
        #     normally-queued missions are never touched;
        #   - a "pending" mission mixing pending and terminal tasks
        #     fails it too (dispatch owns that case — the dialer keeps
        #     offering the pending tasks);
        #   - a taskless mission is skipped (a vacuous all() must not
        #     read as "finished").
        # settle_mission is the same shared tail every agent-frame
        # handler uses; the finalize then goes through the retry scan's
        # path (retry=True) so a failing attempt honours
        # FINALIZE_RETRY_BACKOFF_SEC instead of being re-attempted on
        # every 15 s pass. The heal is logged as a WARNING (recovery
        # path — must be visible).
        stranded: dict[str, tuple[str, str]] = {}
        for mission in (
            db.query(CaptureMission)
            .filter(
                CaptureMission.finalized_at.is_(None),
                CaptureMission.state.notin_(mission_service.TERMINAL_TASK_STATES),
            )
            .all()
        ):
            tasks = mission.tasks
            if not tasks or not all(
                task.state in mission_service.TERMINAL_TASK_STATES for task in tasks
            ):
                continue
            before = mission.state
            mission_service.settle_mission(mission)
            if mission.state == before:
                continue  # aggregate already agreed; nothing to heal
            stranded[mission.id] = (before, mission.state)

        # Retry scan: terminal missions that were never finalized (a
        # previous finalize attempt failed) — the idempotent claim makes a
        # re-attempt harmless and gives the sweep its self-healing role.
        # retry=True honours the failure backoff (no audit spam while the
        # failure persists).
        retry_ids = [
            row[0]
            for row in db.query(CaptureMission.id)
            .filter(
                CaptureMission.finalized_at.is_(None),
                CaptureMission.state.in_(mission_service.TERMINAL_TASK_STATES),
            )
            .all()
        ]
        db.commit()
    finally:
        if own_db:
            db.close()

    # Post-commit: publish + finalize OUTSIDE the sweep transaction.
    for transition in transitions:
        state = touched_missions.get(transition["mission_id"])
        if state is not None:
            mission_live.publish_status(
                transition["mission_id"],
                state,
                f"agent {transition['agent_cn']} orphaned",
            )
    for mission_id, (before, after) in stranded.items():
        # The heal is itself a state transition an open live view must
        # see, and a recovery path that must stay visible in the logs.
        mission_live.publish_status(
            mission_id,
            after,
            f"sweep healed stranded aggregate ({before} -> {after})",
        )
        log.warning(
            "orphan sweep: healed stranded mission %s (state %s -> %s;"
            " all tasks terminal)",
            mission_id,
            before,
            after,
        )
    handled: set[str] = set()
    for mission_id in dict.fromkeys(t["mission_id"] for t in transitions):
        _sweep_finalize_and_publish(mission_id, retry=False)
        handled.add(mission_id)
    for mission_id in stranded:
        _sweep_finalize_and_publish(mission_id, retry=True)
        handled.add(mission_id)
    for mission_id in retry_ids:
        if mission_id in handled:
            continue  # finalized (or attempted) via its transition above
        _sweep_finalize_and_publish(mission_id, retry=True)
    if transitions:
        log.warning(
            "orphan sweep: %d task(s) orphaned across missions %s",
            len(transitions),
            sorted(touched_missions),
        )
    # Arm-registry hygiene (issue #16 delta review): tombstones of
    # missions this sweep terminalized are dropped here — see
    # _drop_terminal_arm_tombstones for why it must live with the sweep.
    _drop_terminal_arm_tombstones()
    return transitions


# ── Background sweeper thread (owned by the dialer lifecycle) ──────────

_sweeper_thread: threading.Thread | None = None
_sweeper_stop = threading.Event()
_sweeper_lock = threading.Lock()


def start_orphan_sweeper() -> None:
    """Start the periodic sweep daemon (called by DialerThread init when
    capture_orphan_sweep_enabled). Idempotent."""
    global _sweeper_thread
    with _sweeper_lock:
        if _sweeper_thread is not None and _sweeper_thread.is_alive():
            return
        _sweeper_stop.clear()
        _sweeper_thread = threading.Thread(
            target=_sweeper_loop, name="capture-orphan-sweep", daemon=True
        )
        _sweeper_thread.start()


def stop_orphan_sweeper() -> None:
    """Stop the sweeper daemon (DialerThread.shutdown / tests)."""
    global _sweeper_thread
    _sweeper_stop.set()
    with _sweeper_lock:
        thread, _sweeper_thread = _sweeper_thread, None
    if thread is not None and thread.is_alive():
        thread.join(timeout=5)


def _sweeper_loop() -> None:
    while not _sweeper_stop.wait(SWEEP_INTERVAL_SEC):
        try:
            run_orphan_sweep()
        except Exception:
            # The sweep must never die: the next tick retries.
            log.exception("orphan sweep pass failed")


# ── Retention (capture_retention_days, startup-cleanup pattern) ────────


def sweep_capture_artifacts(db: DbSession) -> dict:
    """Remove raw chunk artifacts of FINALIZED missions past the
    retention horizon (capture_retention_days, 0 = infinite no-op).

    Removable once the session exists (pcapstore holds the durable
    capture): the .pcap.gz chunk files and their emptied per-agent
    directories. Deliberately KEPT: topology.json (the mission's persisted
    live graph keeps serving with a consistent fingerprint), the
    capture_chunks rows (provenance + UI counters) and the mission/audit
    rows (never retention-deleted in v1; audit is append-only).

    Returns {"missions": [...], "files_removed": n} (missions whose files
    were actually removed).
    """
    retention_days = settings.capture_retention_days
    if retention_days <= 0:
        return {"missions": [], "files_removed": 0}
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    missions = (
        db.query(CaptureMission)
        .filter(
            CaptureMission.session_id.isnot(None),
            CaptureMission.ended_at.isnot(None),
            CaptureMission.ended_at < cutoff,
        )
        .all()
    )
    removed_total = 0
    touched: list[str] = []
    for mission in missions:
        mission_dir = settings.capture_chunks_dir / safe_component(mission.id)
        if not mission_dir.is_dir():
            continue
        removed = 0
        for agent_dir in sorted(mission_dir.iterdir()):
            if not agent_dir.is_dir():
                continue  # topology.json etc. stay
            for artifact in agent_dir.iterdir():
                if artifact.is_file():
                    artifact.unlink(missing_ok=True)
                    removed += 1
            if not any(agent_dir.iterdir()):
                agent_dir.rmdir()
        if removed:
            removed_total += removed
            touched.append(mission.id)
            capture_audit.record_audit(
                db,
                "capture_artifacts_pruned",
                mission_id=mission.id,
                detail={
                    "files_removed": removed,
                    "retention_days": retention_days,
                },
            )
    if touched:
        db.commit()
        log.info(
            "retention sweep: removed %d chunk artifact file(s) for missions %s",
            removed_total,
            touched,
        )
    return {"missions": touched, "files_removed": removed_total}
