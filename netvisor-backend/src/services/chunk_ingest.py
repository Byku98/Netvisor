"""Chunk ingest (Branch 2, slice 3 — milestone A).

Persist-then-ack path for agent chunk frames (PROTOCOL.md §4, decision
#16 ack-then-delete): the agent FREES a chunk the moment the ack arrives,
so NV may ack ONLY after the bytes are durably on disk (file fsynced +
renamed into place, then the DB row committed). Anything else — malformed
payload, unknown mission, storage failure — is NOT acked; the agent
retries (~2 s) and parks after 4 failed attempts per PROTOCOL.md §4, and
a reconnect re-delivers parked chunks with identical bytes, so every
no-ack path here is safe by construction. The connection is never closed
for a bad chunk: chunk frames are data, not protocol violations.

What this module deliberately does NOT do (milestone B):
- no gzip decompression, no pcap parsing, no topology work — the raw
  gzipped bytes are persisted as delivered;
- no ordering — chunks may arrive out of order (buffered retries),
  storage accepts any order and milestone B orders by seq.

Consequently capture_missions.bundled_bytes (the protocol size-cap
metric, UNCOMPRESSED pcap bytes per §3) is left untouched here: gzip
bytes would poison that column's meaning; milestone B fills it when it
decompresses. Per-chunk compressed sizes live on the capture_chunks rows
and in the in-memory stats.

DB discipline mirrors the dialer helpers: ingest runs on a worker thread
(asyncio.to_thread) and opens its OWN short-lived SessionLocal, never
sharing a session across threads.
"""

import hashlib
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureChunk, CaptureMission
from src.logging import get_logger
from src.services import capture_audit

log = get_logger("chunk_ingest")

# ── Payload parsing (PROTOCOL.md §4 layout) ────────────────────────────
#
#     id_len: u8 | mission_id bytes | seq: uint32 BE | gzipped pcap

GZIP_MAGIC = b"\x1f\x8b"
# mission ids are UUIDs (36 chars) in practice; anything beyond a sane
# identifier length is treated as malformed rather than persisted under a
# filesystem path built from it.
MAX_MISSION_ID_LEN = 255


class ChunkPayloadError(Exception):
    """Chunk payload failed pre-persist sanity checks (never acked)."""


@dataclass(frozen=True)
class ParsedChunk:
    mission_id: str
    seq: int
    gzip_data: bytes


def parse_chunk_payload(payload: bytes) -> ParsedChunk:
    """Split a CHUNK frame payload into (mission_id, seq, gzip bytes).

    Raises ChunkPayloadError on any malformed layout: truncated header,
    empty/oversized mission id, non-UTF-8 mission id, or payload body
    without the gzip magic (§7: the payload is a gzipped classic pcap;
    the pcap magic INSIDE the gzip is verified in milestone B when the
    bytes are decompressed — deliberately not here, off the session loop).
    """
    if len(payload) < 5:  # id_len(1) + seq(4) minimum
        raise ChunkPayloadError("chunk payload too short for the id_len/seq header")
    id_len = payload[0]
    if id_len == 0:
        raise ChunkPayloadError("chunk mission_id is empty (id_len=0)")
    if id_len > MAX_MISSION_ID_LEN:
        raise ChunkPayloadError(f"chunk id_len {id_len} exceeds {MAX_MISSION_ID_LEN}")
    if len(payload) < 1 + id_len + 4:
        raise ChunkPayloadError(
            f"chunk payload truncated: {len(payload)} bytes cannot carry "
            f"id_len={id_len} + seq(4)"
        )
    try:
        mission_id = payload[1 : 1 + id_len].decode("utf-8")
    except UnicodeDecodeError:
        raise ChunkPayloadError("chunk mission_id is not valid UTF-8") from None
    if not mission_id:
        raise ChunkPayloadError("chunk mission_id is empty")
    seq = int.from_bytes(payload[1 + id_len : 1 + id_len + 4], "big")
    gzip_data = payload[1 + id_len + 4 :]
    if len(gzip_data) < 2 or gzip_data[:2] != GZIP_MAGIC:
        raise ChunkPayloadError("chunk payload body is not gzip data (bad magic)")
    return ParsedChunk(mission_id=mission_id, seq=seq, gzip_data=gzip_data)


# ── Storage layout ─────────────────────────────────────────────────────

_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9._-]")


def safe_component(value: str) -> str:
    """Filesystem-safe directory component for a mission id / agent CN.

    Both values are NV-controlled (mission ids are NV-issued UUIDs, agent
    CNs come from certs our CA issued), but the chunk path is built from
    wire data, so it is sanitized defensively: anything outside
    [A-Za-z0-9._-] becomes "_", and "." / ".." cannot survive.
    """
    cleaned = _SAFE_COMPONENT.sub("_", value)[:128].strip(".")
    return cleaned or "_"


def chunk_file_path(mission_id: str, agent_cn: str, seq: int) -> Path:
    """Durable location of one chunk:
    {capture_chunks_dir}/{mission_id}/{agent_cn}/{seq:08d}.pcap.gz"""
    return (
        settings.capture_chunks_dir
        / safe_component(mission_id)
        / safe_component(agent_cn)
        / f"{seq:08d}.pcap.gz"
    )


def _write_chunk_file(path: Path, gzip_data: bytes) -> None:
    """Write the chunk bytes durably: temp file in the target directory,
    fsync, then atomic os.replace over the final name (same convention as
    pcap_store.write_blob). fsync matters: the ack that follows promises
    the agent the bytes survived."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp, "wb") as handle:
            handle.write(gzip_data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


# Losing a concurrent same-(mission, agent, seq) race at the os.replace
# step (Windows only — see ingest_chunk): the winner commits its tracking
# row milliseconds after its own replace, so the loser's re-query must
# bridge that gap to resolve the race as the duplicate it is instead of
# misreporting a storage failure. Bounded and tiny: success costs no
# sleeps at all, and the worst case (~80 ms before re-raising) is
# negligible next to the agent's ~2 s retry cycle. The replace itself is
# deliberately NEVER retried — a blind retry could overwrite the winner's
# file with conflicting bytes (first stored capture wins, PROTOCOL.md §4).
_RACE_RECHECK_ATTEMPTS = 5
_RACE_RECHECK_DELAY_S = 0.02


def _stored_row_after_race(
    db, mission_id: str, agent_cn: str, seq: int
) -> CaptureChunk | None:
    """Re-query for the winner's row after losing a concurrent race.

    Returns the committed CaptureChunk for (mission_id, agent_cn, seq),
    or None once the bounded re-check window is exhausted (the caller
    then re-raises the original storage error). Runs on a worker thread,
    so the tiny sleeps never block the session loop.
    """
    for attempt in range(_RACE_RECHECK_ATTEMPTS):
        row = (
            db.query(CaptureChunk)
            .filter_by(mission_id=mission_id, agent_cn=agent_cn, seq=seq)
            .first()
        )
        if row is not None:
            return row
        if attempt + 1 < _RACE_RECHECK_ATTEMPTS:
            time.sleep(_RACE_RECHECK_DELAY_S)
    return None


# ── In-memory per-mission stats (milestone B builds on this) ───────────


@dataclass(frozen=True)
class MissionChunkStats:
    """Per-mission chunk counters (in-memory, this process only)."""

    received: int = 0  # parseable chunk payloads ingested (any outcome)
    acked: int = 0  # chunks newly stored (each got exactly one first ack)
    duplicates: int = 0  # deliveries of an already-stored (agent, seq)
    unknown: int = 0  # chunks for missions NV does not know (never acked)
    stored_bytes: int = 0  # compressed bytes newly persisted


@dataclass
class _MutableStats:
    """Lock-guarded accumulator behind a MissionChunkStats snapshot."""

    received: int = 0
    acked: int = 0
    duplicates: int = 0
    unknown: int = 0
    stored_bytes: int = 0

    def snapshot(self) -> MissionChunkStats:
        return MissionChunkStats(
            received=self.received,
            acked=self.acked,
            duplicates=self.duplicates,
            unknown=self.unknown,
            stored_bytes=self.stored_bytes,
        )


_STATS_LOCK = threading.Lock()
_STATS: dict[str, _MutableStats] = {}
_MALFORMED_COUNT = 0


def _bump(mission_id: str, **deltas) -> None:
    with _STATS_LOCK:
        stats = _STATS.setdefault(mission_id, _MutableStats())
        stats.received += deltas.get("received", 0)
        stats.acked += deltas.get("acked", 0)
        stats.duplicates += deltas.get("duplicates", 0)
        stats.unknown += deltas.get("unknown", 0)
        stats.stored_bytes += deltas.get("stored_bytes", 0)


def mission_stats(mission_id: str) -> MissionChunkStats:
    """A snapshot of one mission's counters (zeroed when never seen)."""
    with _STATS_LOCK:
        stats = _STATS.get(mission_id)
        return stats.snapshot() if stats is not None else MissionChunkStats()


def malformed_count() -> int:
    """Global counter of chunks that failed pre-persist sanity checks."""
    with _STATS_LOCK:
        return _MALFORMED_COUNT


def reset_stats() -> None:
    """Drop all counters (tests)."""
    global _MALFORMED_COUNT
    with _STATS_LOCK:
        _STATS.clear()
        _MALFORMED_COUNT = 0


# ── Ingest core ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IngestResult:
    outcome: str  # "stored" | "duplicate" | "unknown_mission"
    size_bytes: int
    sha256: str


def _resolve_duplicate(
    db,
    mission_id: str,
    agent_cn: str,
    seq: int,
    sha256: str,
    size_bytes: int,
) -> IngestResult | None:
    """Resolve a lost same-(mission, agent, seq) race as a duplicate.

    Shared by both race paths (the Windows PermissionError at os.replace
    and the cross-platform IntegrityError at commit): re-queries for the
    winner's committed row; None means the bounded re-check window ran
    out with no winner — the caller re-raises its original storage error
    (no ack without proven durability). Otherwise the conflict flag is
    computed from the sha comparison — an IntegrityError can carry
    DIFFERENT bytes for the same key just like the file race can; the
    FIRST stored capture wins either way (PROTOCOL.md §4) — audited as
    chunk_duplicate with that true flag, committed, stats bumped, and
    the duplicate IngestResult returned for the caller's re-ack.
    Conflicting bytes log.error for parity with the pre-persist
    duplicate path.
    """
    winner = _stored_row_after_race(db, mission_id, agent_cn, seq)
    if winner is None:
        return None
    conflict = winner.sha256 != sha256
    if conflict:
        log.error(
            "chunk conflict: (mission %s, agent %s, seq %d) already stored "
            "with sha256 %s; redelivery carries %s (PROTOCOL.md §4 requires "
            "identical bytes); keeping the stored capture",
            mission_id,
            agent_cn,
            seq,
            winner.sha256,
            sha256,
        )
    capture_audit.record_audit(
        db,
        "chunk_duplicate",
        mission_id=mission_id,
        agent_cn=agent_cn,
        detail={"seq": seq, "sha256": sha256, "conflict": conflict},
    )
    db.commit()
    _bump(mission_id, received=1, duplicates=1)
    return IngestResult("duplicate", size_bytes, sha256)


def ingest_chunk(agent_cn: str, mission_id: str, seq: int, gzip_data: bytes) -> IngestResult:
    """Persist one chunk (file + DB row) or recognize it as a duplicate.

    Runs on a worker thread (asyncio.to_thread from the dialer); opens
    and closes its own DB session. NEVER raises for protocol-level
    situations (unknown mission, duplicate) — those are outcomes. Storage
    errors (disk, DB) DO raise: the caller must not ack bytes whose
    durability is unproven.

    Duplicate handling (PROTOCOL.md §4): a (mission_id, agent_cn, seq)
    already on file is re-acked as a no-op — no second row, no file
    rewrite, an audit row per PROTOCOL review. Conflicting bytes for an
    already-stored seq violate §4 ("payloads are identical bytes for a
    given (mission_id, seq)"): the FIRST stored capture wins, the
    conflict is audited, and the chunk is still re-acked (the agent frees
    it; NV cannot merge two different captures under one seq anyway).

    Unknown mission (e.g. NV DB loss): audit + no ack, connection stays
    up — the agent retries then parks; if the mission comes back (DB
    restored / re-created) a reconnect re-delivers the parked chunks.

    Concurrent same-key deliveries race twice. On Linux the file rename
    silently overwrites and the UNIQUE constraint decides at commit time
    (IntegrityError -> duplicate). On Windows the losing os.replace raises
    PermissionError (WinError 5) instead — resolved by re-querying for
    the winner's row: committed -> the duplicate outcome (re-acked, our
    temp file already removed); still absent -> a genuine storage error,
    re-raised (no ack). The durability invariant is untouched either way:
    the winner only ever acks past its own fsync + replace + commit, and
    the loser only acks past SEEING the winner's committed row.
    """
    size_bytes = len(gzip_data)
    sha256 = hashlib.sha256(gzip_data).hexdigest()
    with SessionLocal() as db:
        mission = db.query(CaptureMission).filter_by(id=mission_id).first()
        if mission is None:
            capture_audit.record_audit(
                db,
                "chunk_unknown_mission",
                mission_id=mission_id,
                agent_cn=agent_cn,
                detail={"seq": seq, "size_bytes": size_bytes, "sha256": sha256},
            )
            db.commit()
            _bump(mission_id, received=1, unknown=1)
            log.warning(
                "chunk for unknown mission %s (agent %s, seq %d) not stored, not acked",
                mission_id,
                agent_cn,
                seq,
            )
            return IngestResult("unknown_mission", size_bytes, sha256)

        existing = (
            db.query(CaptureChunk)
            .filter_by(mission_id=mission_id, agent_cn=agent_cn, seq=seq)
            .first()
        )
        if existing is not None:
            conflict = existing.sha256 != sha256
            if conflict:
                log.error(
                    "chunk conflict: (mission %s, agent %s, seq %d) already stored "
                    "with sha256 %s; redelivery carries %s (PROTOCOL.md §4 requires "
                    "identical bytes); keeping the stored capture",
                    mission_id,
                    agent_cn,
                    seq,
                    existing.sha256,
                    sha256,
                )
            capture_audit.record_audit(
                db,
                "chunk_duplicate",
                mission_id=mission_id,
                agent_cn=agent_cn,
                detail={"seq": seq, "sha256": sha256, "conflict": conflict},
            )
            db.commit()
            _bump(mission_id, received=1, duplicates=1)
            return IngestResult("duplicate", size_bytes, sha256)

        # Persist-then-ack: file first (fsynced), then the tracking row.
        path = chunk_file_path(mission_id, agent_cn, seq)
        try:
            _write_chunk_file(path, gzip_data)
        except PermissionError:
            # Windows-only race (see the docstring): two ingests of the
            # same (mission, agent, seq) replace onto the same destination
            # and the loser gets WinError 5 instead of Linux's silent
            # overwrite. Our temp file is already gone (_write_chunk_file
            # unlinks it before re-raising). If the winner's row is
            # committed by now, this delivery is the duplicate it looks
            # like — resolve it as one (audit + re-ack); otherwise the
            # error is genuine (disk/permission) and must propagate: no
            # ack without proven durability. The replace is never retried
            # — a blind retry could overwrite the winner's file with
            # conflicting bytes.
            db.rollback()  # drop the read snapshot; the re-query must see the winner
            result = _resolve_duplicate(db, mission_id, agent_cn, seq, sha256, size_bytes)
            if result is None:
                raise
            log.debug(
                "lost the file race for seq %d (mission %s, agent %s); "
                "winner's row committed, resolved as duplicate",
                seq,
                mission_id,
                agent_cn,
            )
            return result
        db.add(
            CaptureChunk(
                mission_id=mission_id,
                agent_cn=agent_cn,
                seq=seq,
                size_bytes=size_bytes,
                sha256=sha256,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            # Concurrent delivery of the same (mission, agent, seq): the
            # unique constraint is the idempotency anchor — one row won.
            # Never delete the file here: the winning row (possibly the
            # other thread's) points at it. _resolve_duplicate confirms
            # the anchor actually fired by re-querying and returns None
            # when no row exists for this key — then the IntegrityError
            # is a genuine DB failure and must propagate (no ack without
            # proven durability).
            db.rollback()
            result = _resolve_duplicate(db, mission_id, agent_cn, seq, sha256, size_bytes)
            if result is None:
                raise
            return result
        _bump(mission_id, received=1, acked=1, stored_bytes=size_bytes)
        log.debug(
            "stored chunk seq %d for mission %s (agent %s, %d bytes)",
            seq,
            mission_id,
            agent_cn,
            size_bytes,
        )
        return IngestResult("stored", size_bytes, sha256)


def record_malformed_chunk(agent_cn: str, payload_size: int, reason: str) -> None:
    """Audit + count a chunk that failed pre-persist sanity checks.

    mission_id is deliberately absent from the audit row: a malformed
    header may not yield a trustworthy mission id at all (the reason
    string carries whatever the parser did determine). Never acked by the
    caller — the agent retries the identical bytes, then parks them.
    """
    global _MALFORMED_COUNT
    with SessionLocal() as db:
        capture_audit.record_audit(
            db,
            "chunk_malformed",
            agent_cn=agent_cn,
            detail={"payload_size": payload_size, "reason": reason},
        )
        db.commit()
    with _STATS_LOCK:
        _MALFORMED_COUNT += 1
    log.warning("malformed chunk from agent %s (%d bytes): %s", agent_cn, payload_size, reason)
