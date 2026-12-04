"""Outbound mTLS dialer (Branch 2, live capture) — decision #11.

NV is ALWAYS the dialer: agents are dumb TLS listeners (possibly behind
NAT/firewall), so every connection originates here. Architecture on
purpose: a single DialerThread — a daemon threading.Thread owning its own
asyncio event loop (loop.run_forever()) — hosts all agent connections.
The dialer deliberately does NOT attach to uvicorn's event loop because
production serves the API through WSGI/Passenger (no persistent loop to
attach to) and the test suite uses TestClient; a self-owned thread keeps
both environments identical.

DB access inside the loop goes through asyncio.to_thread with short-lived
SessionLocal sessions (SQLite, check_same_thread=False already): every
helper opens its OWN session and closes it in finally; no session is ever
shared across threads, and each helper commits where it writes.

The mission API notifies this module fire-and-forget after committing
(notify_mission_created / notify_mission_stop) — a dispatch failure never
fails an already-committed request. notify_mission_created only dials:
the fresh connection picks up pending offers automatically after hello
(_pending_offers), so no queue handoff is needed.

Reconnect semantics (PROTOCOL.md sections 2/5): one active NV connection
per agent. On (re)connect NV re-sends ONLY pending offers (task state
"pending" with a pending mission) and pending stops (tasks in the
NV-internal "stopping" state). Running missions are NEVER re-offered —
the agent keeps them alive across NV reconnects (watchdog, decision #12)
and re-offering a running mission_id is not in the protocol.

Security posture (PROTOCOL.md section 1): TLS 1.3 only, mTLS both ways.
The agent presents its host cert; NV verifies the chain against OUR
capture CA and manually compares the peer CN with the expected agent CN
(check_hostname stays False because agent certs are CN-only, issued from
our CSR flow without SAN dNSName). NV presents the client certificate
issued by the same CA (capture_ca.ensure_nv_client_cert). Logs carry CNs,
mission ids and state transitions only — never keys, tokens or raw
signature material.
"""

import asyncio
import contextlib
import json
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureMission, CaptureMissionTask, User
from src.logging import get_logger
from src.services import (
    agent_registry,
    capture_audit,
    capture_ca,
    frame_codec,
    mission_protocol,
    mission_service,
)

log = get_logger("dialer")

# Dial/connect timeout for one TLS attempt (asyncio.wait_for).
CONNECT_TIMEOUT_SEC = 5.0
# Timeout for the agent's first frame (hello always comes first,
# PROTOCOL.md section 2); a dial that hangs here is a broken agent.
HELLO_TIMEOUT_SEC = 10.0
# Sync-side timeout for run_coroutine_threadsafe().result() in the notify
# hooks: a route must never block longer than this on a wedged loop.
NOTIFY_TIMEOUT_SEC = 5.0
# Reconnect backoff: doubled per consecutive failed attempt, capped, and
# reset after every session that completed the hello handshake.
RECONNECT_BACKOFF_START_SEC = 2.0
RECONNECT_BACKOFF_MAX_SEC = 30.0
# In-memory last-seen is flushed to the DB at most this often per
# connection (any received frame refreshes the in-memory value).
LAST_SEEN_FLUSH_SEC = 30.0

# Agent-reported task states accepted on mission_status frames
# (PROTOCOL.md section 3). Unknown values are ignored with a warning.
_AGENT_TASK_STATES = ("starting", "running") + mission_service.TERMINAL_TASK_STATES


@contextlib.contextmanager
def _db_session():
    """Short-lived session for one to_thread DB helper (never shared
    across threads)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _compact_json(message: dict) -> bytes:
    """Protocol JSON: compact separators, UTF-8."""
    return json.dumps(message, separators=(",", ":")).encode("utf-8")


def _cert_common_name(cert: x509.Certificate) -> str:
    """The certificate's subject CN ("" when absent), as str."""
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if not attrs:
        return ""
    value = attrs[0].value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


# ── to_thread DB helpers (each opens and closes its own session) ───────


def _get_agent_endpoint(cn: str) -> tuple[str, int] | None:
    """The agent's declared listen endpoint, or None (row gone/missing)."""
    with _db_session() as db:
        agent = agent_registry.get_agent(db, cn)
        if agent is None or not agent.listen_addr or not agent.listen_port:
            return None
        return agent.listen_addr, agent.listen_port


def _hello_online(cn: str, capabilities: dict | None) -> None:
    """A valid hello proves liveness: mark_online (+ capability sheet
    refresh when the hello carries one)."""
    with _db_session() as db:
        agent_registry.mark_online(db, cn)
        if isinstance(capabilities, dict):
            agent_registry.set_capability_sheet(db, cn, capabilities)
        db.commit()


def _mark_offline(cn: str) -> None:
    """Best-effort offline bookkeeping (row may be gone)."""
    with _db_session() as db:
        agent_registry.mark_offline(db, cn)
        db.commit()


def _refresh_last_seen(cn: str) -> None:
    with _db_session() as db:
        agent_registry.refresh_last_seen(db, cn)
        db.commit()


def _agent_has_active_tasks(cn: str) -> bool:
    """True while the agent holds any task in a slot-holding state
    (pending/starting/running/stopping) — drives the reconnect decision."""
    with _db_session() as db:
        row = (
            db.query(CaptureMissionTask.id)
            .filter(
                CaptureMissionTask.agent_cn == cn,
                CaptureMissionTask.state.in_(mission_service.SLOT_HOLDING_TASK_STATES),
            )
            .first()
        )
        return row is not None


def _pending_offers(cn: str) -> list[dict]:
    """Build + persist dispatch of every pending offer for this agent.

    Pending = task state "pending" AND mission state "pending" (a mission
    whose tasks were all refused/failed is no longer dispatchable).
    Each task flips to "starting" with an audit row BEFORE the frame is
    sent (single commit) — an NV crash between commit and send leaves a
    "starting" task, which is only ever un-stuck by agent frames, never
    re-offered (matches the no-re-offer rule for reconnects).
    """
    with _db_session() as db:
        rows = (
            db.query(CaptureMissionTask, CaptureMission, User)
            .join(CaptureMission, CaptureMissionTask.mission_id == CaptureMission.id)
            .join(User, CaptureMission.owner_user_id == User.id)
            .filter(
                CaptureMissionTask.agent_cn == cn,
                CaptureMissionTask.state == "pending",
                CaptureMission.state == "pending",
            )
            .all()
        )
        envelopes = []
        for task, mission, owner in rows:
            payload = mission_protocol.build_mission_payload(
                task.filter_json,
                mission_id=mission.id,
                host=task.agent_cn,  # host == agent identity (its cert CN)
                owner=owner.username,  # NV user from the JWT (PROTOCOL.md §3)
                reason=mission.reason,
                interfaces=task.interfaces,
                duration_sec=mission.requested_duration_sec,
            )
            envelope = mission_protocol.build_mission_envelope(payload)
            task.state = "starting"
            capture_audit.record_audit(
                db,
                "mission_offered",
                mission_id=mission.id,
                agent_cn=cn,
                detail={"key_id": envelope["key_id"]},
            )
            envelopes.append(envelope)
        if envelopes:
            db.commit()
        return envelopes


def _pending_stops(cn: str) -> list[str]:
    """Mission ids of this agent's tasks in the NV-internal "stopping"
    state (stop-across-reconnect + the notify path when the connection
    was down). NOT for running missions in general."""
    with _db_session() as db:
        rows = (
            db.query(CaptureMissionTask.mission_id)
            .filter(
                CaptureMissionTask.agent_cn == cn,
                CaptureMissionTask.state == mission_service.STOPPING_TASK_STATE,
            )
            .all()
        )
        return [row[0] for row in rows]


def _find_task(db, cn: str, mission_id) -> CaptureMissionTask | None:
    """The (agent_cn, mission_id) task row, or None."""
    if not isinstance(mission_id, str) or not mission_id:
        return None
    return (
        db.query(CaptureMissionTask)
        .filter(
            CaptureMissionTask.agent_cn == cn,
            CaptureMissionTask.mission_id == mission_id,
        )
        .first()
    )


def _settle_mission(mission: CaptureMission) -> None:
    """Recompute the aggregate state + stamp ended_at when all tasks are
    terminal (shared tail of every agent-frame handler)."""
    mission.state = mission_service.compute_mission_state(mission.tasks)
    if mission.state in mission_service.TERMINAL_TASK_STATES and mission.ended_at is None:
        mission.ended_at = datetime.now(UTC)


def _handle_mission_accept(cn: str, mission_id) -> None:
    """mission_accept: task -> "running" (idempotent), mission.started_at
    stamped once, aggregate recomputed, audit row appended."""
    with _db_session() as db:
        task = _find_task(db, cn, mission_id)
        if task is None:
            log.warning(
                "mission_accept for unknown task (agent %s, mission %s)", cn, mission_id
            )
            return
        if task.state == "running":
            return  # idempotent
        if task.state not in ("starting", "pending"):
            log.warning(
                "mission_accept ignored: task (agent %s, mission %s) in state %s",
                cn,
                mission_id,
                task.state,
            )
            return
        task.state = "running"
        mission = task.mission
        if mission.started_at is None:
            mission.started_at = datetime.now(UTC)
        _settle_mission(mission)
        capture_audit.record_audit(
            db, "mission_accepted", mission_id=mission.id, agent_cn=cn
        )
        db.commit()
        log.info("mission %s accepted by agent %s", mission.id, cn)


def _handle_mission_refuse(cn: str, mission_id, code, detail) -> None:
    """mission_refuse: task -> "failed" with the agent's refusal code."""
    with _db_session() as db:
        task = _find_task(db, cn, mission_id)
        if task is None:
            log.warning(
                "mission_refuse for unknown task (agent %s, mission %s)", cn, mission_id
            )
            return
        if task.state in mission_service.TERMINAL_TASK_STATES:
            log.warning(
                "mission_refuse ignored: task (agent %s, mission %s) already %s",
                cn,
                mission_id,
                task.state,
            )
            return
        task.state = "failed"
        mission = task.mission
        _settle_mission(mission)
        capture_audit.record_audit(
            db,
            "mission_refused",
            mission_id=mission.id,
            agent_cn=cn,
            detail={"code": code, "detail": detail},
        )
        db.commit()
        log.warning("mission %s refused by agent %s (code=%s)", mission.id, cn, code)


def _handle_mission_status(cn: str, mission_id, state, detail) -> None:
    """mission_status: map the agent state onto the task ONLY when it
    differs (idempotent — no audit spam for repeated progress reports)."""
    if state not in _AGENT_TASK_STATES:
        log.warning("agent %s reported unknown mission state %r; ignoring", cn, state)
        return
    with _db_session() as db:
        task = _find_task(db, cn, mission_id)
        if task is None:
            log.warning(
                "mission_status for unknown task (agent %s, mission %s)", cn, mission_id
            )
            return
        if task.state == state:
            return
        previous = task.state
        task.state = state
        mission = task.mission
        _settle_mission(mission)
        capture_audit.record_audit(
            db,
            "mission_status",
            mission_id=mission.id,
            agent_cn=cn,
            detail={"state": state, "detail": detail},
        )
        db.commit()
        log.info("mission %s task (agent %s): %s -> %s", mission.id, cn, previous, state)


def _handle_mission_complete(cn: str, mission_id, message: dict) -> None:
    """mission_complete: the FINAL message of a finished mission —
    terminal transition + closing stats into the audit trail."""
    state = message.get("state")
    if state not in mission_service.TERMINAL_TASK_STATES:
        log.warning(
            "agent %s sent mission_complete with non-terminal state %r; ignoring",
            cn,
            state,
        )
        return
    with _db_session() as db:
        task = _find_task(db, cn, mission_id)
        if task is None:
            log.warning(
                "mission_complete for unknown task (agent %s, mission %s)",
                cn,
                mission_id,
            )
            return
        task.state = state
        mission = task.mission
        _settle_mission(mission)
        detail: dict = {"state": state}
        if message.get("detail"):
            detail["detail"] = str(message["detail"])
        for key in ("packets", "bytes", "chunks_sent", "chunks_dropped"):
            value = message.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                detail[key] = value
        capture_audit.record_audit(
            db, "mission_complete", mission_id=mission.id, agent_cn=cn, detail=detail
        )
        db.commit()
        log.info("mission %s complete (agent %s): %s", mission.id, cn, state)


# ── Connection handler ─────────────────────────────────────────────────


class _ConnectionEnded(Exception):
    """Internal: the connection task must end (agent row gone/endpoint
    missing) — not an error, just control flow out of _run_once."""


class AgentConnection:
    """One connection lifecycle for a single agent CN.

    run() owns the connection until the agent has no active tasks: dial,
    verify the peer identity, handle the hello, dispatch pending
    offers/stops, heartbeat (ping/pong), process agent frames, and
    reconnect with backoff while active tasks remain.
    """

    def __init__(self, cn: str):
        self.cn = cn
        self._ping_seq = 0
        self._last_seen: datetime | None = None
        self._chunks_seen = 0
        self._writer: asyncio.StreamWriter | None = None  # live while connected

    async def run(self) -> None:
        backoff = RECONNECT_BACKOFF_START_SEC
        try:
            while True:
                try:
                    completed_session = await self._run_once()
                except _ConnectionEnded:
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("connection to agent %s failed", self.cn)
                    completed_session = False
                # The connection dropped (gracefully or not): offline
                # bookkeeping before the reconnect decision.
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(_mark_offline, self.cn)
                if completed_session:
                    backoff = RECONNECT_BACKOFF_START_SEC
                if not await asyncio.to_thread(_agent_has_active_tasks, self.cn):
                    break
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_BACKOFF_MAX_SEC)
        finally:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(_mark_offline, self.cn)

    async def _run_once(self) -> bool:
        """One dial + session. Returns True when the hello handshake
        completed (the reconnect backoff resets); False after a failed
        handshake. Raises for dial errors (caller backoffs) and
        _ConnectionEnded to stop the task."""
        endpoint = await asyncio.to_thread(_get_agent_endpoint, self.cn)
        if endpoint is None:
            log.warning(
                "agent %s has no registry row or listen endpoint; ending connection",
                self.cn,
            )
            raise _ConnectionEnded()
        host, port = endpoint
        # StreamReader limit above the max frame size so chunk frames
        # (slice 3) never trip the internal buffer guard.
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                host,
                port,
                ssl=self._tls_context(),
                limit=frame_codec.MAX_FRAME_BYTES + 1024,
            ),
            timeout=CONNECT_TIMEOUT_SEC,
        )
        try:
            self._writer = writer
            if not await self._verify_peer(writer):
                return False
            if not await self._handle_hello(reader, writer):
                return False
            # Fresh-connection dispatch: pending offers first, then stops
            # (never re-offers of running missions — module docstring).
            for envelope in await asyncio.to_thread(_pending_offers, self.cn):
                await self._send_json(writer, frame_codec.MISSION, envelope)
            for mission_id in await asyncio.to_thread(_pending_stops, self.cn):
                await self.send_mission_stop(mission_id)
            await self._session_loop(reader, writer)
            return True
        finally:
            self._writer = None
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _tls_context(self) -> ssl.SSLContext:
        """TLS 1.3 client context: OUR capture CA as the only trust anchor
        + NV's mission client cert (mTLS both directions).

        check_hostname stays False because agent certs are CN-only
        certificates issued from our CSR flow (no SAN dNSName to match);
        the identity check happens explicitly after the handshake by
        comparing the peer certificate CN with the expected agent CN
        (_verify_peer). load_cert_chain needs file paths, so we hand it
        the persisted files — exactly the content ensure_nv_client_cert()
        returns (it either loaded those files or wrote them).
        """
        ca = capture_ca.get_capture_ca()
        capture_ca.ensure_nv_client_cert()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_verify_locations(
            cadata=ca.cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
        )
        ctx.load_cert_chain(
            str(settings.capture_ca_dir / capture_ca.NV_CLIENT_CERT_FILENAME),
            str(settings.capture_ca_dir / capture_ca.NV_CLIENT_KEY_FILENAME),
        )
        return ctx

    async def _verify_peer(self, writer: asyncio.StreamWriter) -> bool:
        """Post-handshake identity check: the peer certificate's CN must
        EQUAL the expected agent CN (the cert chain itself is already
        verified against our CA during the handshake)."""
        ssl_object = writer.get_extra_info("ssl_object")
        peer_der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
        if not peer_der:
            log.warning("agent %s presented no peer certificate; closing", self.cn)
            return False
        peer_cn = _cert_common_name(x509.load_der_x509_certificate(peer_der))
        if peer_cn != self.cn:
            log.warning(
                "agent %s presented peer CN '%s'; closing (CN mismatch)", self.cn, peer_cn
            )
            return False
        return True

    async def _handle_hello(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        """The agent's first frame MUST be hello with protocol == 1
        (PROTOCOL.md section 2); anything else gets an error frame (when
        possible) and a close."""
        try:
            frame_type, payload = await asyncio.wait_for(
                frame_codec.read_frame(reader), timeout=HELLO_TIMEOUT_SEC
            )
        except TimeoutError:
            log.warning("agent %s sent no hello within %ss", self.cn, HELLO_TIMEOUT_SEC)
            return False
        except frame_codec.FrameError as exc:
            log.warning("agent %s sent an invalid first frame: %s", self.cn, exc)
            await self._send_error(writer, "bad_request", "invalid frame")
            return False
        if frame_type != frame_codec.HELLO:
            log.warning(
                "agent %s sent frame type 0x%02x instead of hello", self.cn, frame_type
            )
            await self._send_error(writer, "bad_request", "expected hello")
            return False
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            log.warning("agent %s sent a malformed hello; closing", self.cn)
            return False
        capabilities = message.get("capabilities") if isinstance(message, dict) else None
        if not isinstance(message, dict) or message.get("protocol") != 1:
            protocol = message.get("protocol") if isinstance(message, dict) else None
            log.warning("agent %s hello has unsupported protocol %r", self.cn, protocol)
            await self._send_error(writer, "protocol_version", "protocol 1 required")
            return False
        await asyncio.to_thread(
            _hello_online, self.cn, capabilities if isinstance(capabilities, dict) else None
        )
        return True

    async def _session_loop(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Main loop: read frames, ping on heartbeat silence, flush the
        in-memory last-seen to the DB at most every 30 s. Pings only
        matter during silence — any received frame refreshes the agent's
        keepalive timestamp, so a stream of agent frames suppresses them."""
        heartbeat = max(1, settings.capture_heartbeat_interval_sec)
        last_flush = time.monotonic()
        while True:
            try:
                frame_type, payload = await asyncio.wait_for(
                    frame_codec.read_frame(reader), timeout=heartbeat
                )
            except TimeoutError:
                self._ping_seq += 1
                await self._send_json(
                    writer,
                    frame_codec.PING,
                    {
                        "type": "ping",
                        "seq": self._ping_seq,
                        "ts": mission_protocol.rfc3339_utc(datetime.now(UTC)),
                    },
                )
                continue
            self._last_seen = datetime.now(UTC)
            if time.monotonic() - last_flush >= LAST_SEEN_FLUSH_SEC:
                last_flush = time.monotonic()
                await asyncio.to_thread(_refresh_last_seen, self.cn)
            if await self._handle_frame(writer, frame_type, payload):
                return

    async def _handle_frame(
        self, writer: asyncio.StreamWriter, frame_type: int, payload: bytes
    ) -> bool:
        """One agent frame. Returns True when the connection must close."""
        if frame_type == frame_codec.CHUNK:
            # Slice-3 work: chunk ingest. Ignoring a chunk is NOT a
            # protocol violation — the agent retries then parks per §4,
            # so the connection must stay up (no ack, no close).
            self._chunks_seen += 1
            if self._chunks_seen == 1:
                log.info(
                    "chunk received from agent %s; ingest lands in slice 3, not acked yet",
                    self.cn,
                )
            else:
                log.debug(
                    "chunk received from agent %s (#%d)", self.cn, self._chunks_seen
                )
            return False
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            log.warning(
                "agent %s sent malformed JSON (frame type 0x%02x); closing",
                self.cn,
                frame_type,
            )
            return True
        if not isinstance(message, dict):
            log.warning("agent %s sent non-object JSON; closing", self.cn)
            return True

        if frame_type == frame_codec.PONG:
            return False  # in-memory last-seen already refreshed
        if frame_type == frame_codec.MISSION_ACCEPT:
            await asyncio.to_thread(
                _handle_mission_accept, self.cn, message.get("mission_id")
            )
            return False
        if frame_type == frame_codec.MISSION_REFUSE:
            await asyncio.to_thread(
                _handle_mission_refuse,
                self.cn,
                message.get("mission_id"),
                message.get("code"),
                message.get("detail"),
            )
            return False
        if frame_type == frame_codec.MISSION_STATUS:
            await asyncio.to_thread(
                _handle_mission_status,
                self.cn,
                message.get("mission_id"),
                message.get("state"),
                message.get("detail"),
            )
            return False
        if frame_type == frame_codec.MISSION_COMPLETE:
            await asyncio.to_thread(
                _handle_mission_complete, self.cn, message.get("mission_id"), message
            )
            return False
        if frame_type == frame_codec.ERROR:
            log.error(
                "agent %s sent error frame: code=%s detail=%s",
                self.cn,
                message.get("code"),
                message.get("detail"),
            )
            return True

        # Unknown frame types are fatal (PROTOCOL.md section 1): error
        # frame best-effort, then close.
        log.warning(
            "agent %s sent unknown frame type 0x%02x; closing", self.cn, frame_type
        )
        await self._send_error(writer, "bad_request", "unknown frame type")
        return True

    async def _send_json(
        self, writer: asyncio.StreamWriter, frame_type: int, message: dict
    ) -> None:
        writer.write(frame_codec.encode_frame(frame_type, _compact_json(message)))
        await writer.drain()

    async def _send_error(
        self, writer: asyncio.StreamWriter, code: str, detail: str
    ) -> None:
        """Best-effort error frame (the peer may already be gone)."""
        with contextlib.suppress(Exception):
            await self._send_json(
                writer,
                frame_codec.ERROR,
                {"type": "error", "code": code, "detail": detail},
            )

    async def send_mission_stop(self, mission_id: str) -> None:
        """Send one mission_stop on the live connection (no-op when the
        connection is down — the reconnect path re-sends "stopping" tasks)."""
        if self._writer is None:
            return
        await self._send_json(
            self._writer,
            frame_codec.MISSION_STOP,
            {"type": "mission_stop", "mission_id": mission_id},
        )


# ── DialerThread (singleton) ───────────────────────────────────────────


@dataclass
class _ConnectionEntry:
    conn: AgentConnection
    task: "asyncio.Task"


class DialerThread:
    """The daemon thread owning the asyncio loop and all connections.

    All bookkeeping (_connections) happens on the loop thread only; the
    sync notify hooks schedule coroutines onto the loop instead of
    touching it directly.
    """

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._connections: dict[str, _ConnectionEntry] = {}
        self._thread = threading.Thread(
            target=self._run, name="netvisor-dialer", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            log.error("dialer thread failed to start its event loop")

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            self._loop.close()

    # -- called from sync route context --

    def ensure_agent_connection(self, cn: str) -> None:
        """Idempotently schedule the one connection task for cn."""
        if not self._loop_is_running():
            log.error("dialer loop not running; cannot connect to agent %s", cn)
            return
        asyncio.run_coroutine_threadsafe(self._ensure(cn), self._loop)

    def deliver_stop(self, cn: str, mission_id: str) -> None:
        """Deliver one mission_stop: directly on the live connection when
        one exists, else dial a fresh connection (its post-hello dispatch
        re-sends the stop for tasks in the "stopping" state)."""
        if not self._loop_is_running():
            log.error("dialer loop not running; cannot stop mission %s", mission_id)
            return
        future = asyncio.run_coroutine_threadsafe(
            self._deliver_stop(cn, mission_id), self._loop
        )
        try:
            future.result(timeout=NOTIFY_TIMEOUT_SEC)
        except Exception:
            log.exception("stop delivery to agent %s failed (mission %s)", cn, mission_id)

    def shutdown(self) -> None:
        """Cancel all connection tasks and stop the loop (tests only)."""
        if self._loop_is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._cancel_all(), self._loop).result(
                    timeout=10
                )
            except Exception:
                log.exception("dialer shutdown: cancelling connections failed")
            with contextlib.suppress(Exception):
                self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    # -- coroutines: run on the loop thread --

    def _loop_is_running(self) -> bool:
        return self._loop is not None and self._loop.is_running()

    async def _ensure(self, cn: str) -> None:
        entry = self._connections.get(cn)
        if entry is not None and not entry.task.done():
            return
        conn = AgentConnection(cn)
        task = asyncio.create_task(conn.run(), name=f"dialer-conn-{cn}")
        self._connections[cn] = _ConnectionEntry(conn=conn, task=task)
        task.add_done_callback(lambda done, cn=cn: self._forget(cn, done))

    def _forget(self, cn: str, done_task: "asyncio.Task") -> None:
        """Drop the registry entry when ITS task finished (never a newer
        entry that may have replaced it meanwhile)."""
        entry = self._connections.get(cn)
        if entry is not None and entry.task is done_task:
            self._connections.pop(cn, None)

    async def _deliver_stop(self, cn: str, mission_id: str) -> None:
        entry = self._connections.get(cn)
        if entry is not None and not entry.task.done():
            try:
                await entry.conn.send_mission_stop(mission_id)
            except Exception:
                log.exception(
                    "direct mission_stop send failed (agent %s, mission %s); "
                    "the reconnect path will re-send it",
                    cn,
                    mission_id,
                )
            return
        await self._ensure(cn)

    async def _cancel_all(self) -> None:
        for entry in list(self._connections.values()):
            entry.task.cancel()
        await asyncio.gather(
            *(entry.task for entry in list(self._connections.values())),
            return_exceptions=True,
        )
        self._connections.clear()


_DIALER: DialerThread | None = None
_DIALER_LOCK = threading.Lock()


def _get_dialer() -> DialerThread:
    """The process-wide dialer thread (created lazily on first notify)."""
    global _DIALER
    with _DIALER_LOCK:
        if _DIALER is None:
            _DIALER = DialerThread()
        return _DIALER


def reset_dialer() -> None:
    """Stop the dialer thread and drop the singleton (tests)."""
    global _DIALER
    with _DIALER_LOCK:
        instance, _DIALER = _DIALER, None
    if instance is not None:
        instance.shutdown()


def _mission_dial_targets(mission_id: str) -> list[str]:
    """Agent CNs of a mission's tasks (unique, order-preserving)."""
    with _db_session() as db:
        mission = db.query(CaptureMission).filter_by(id=mission_id).first()
        if mission is None:
            return []
        return list(dict.fromkeys(task.agent_cn for task in mission.tasks))


def _mission_stop_targets(mission_id: str) -> list[str]:
    """Agent CNs of the mission's non-terminal tasks — a stop must reach
    every host that may still be capturing."""
    with _db_session() as db:
        rows = (
            db.query(CaptureMissionTask.agent_cn)
            .filter(
                CaptureMissionTask.mission_id == mission_id,
                CaptureMissionTask.state.notin_(mission_service.TERMINAL_TASK_STATES),
            )
            .all()
        )
        return list(dict.fromkeys(row[0] for row in rows))


def notify_mission_created(mission_id: str) -> None:
    """Dial every agent holding a task of this mission (called from the
    sync route context after commit).

    The fresh connection picks up pending offers automatically after
    hello, so no queue handoff is needed. Never raises: a dispatch
    failure must never fail an already-committed request.
    """
    try:
        dialer = _get_dialer()
        for cn in _mission_dial_targets(mission_id):
            dialer.ensure_agent_connection(cn)
    except Exception:
        log.exception("mission %s dispatch failed", mission_id)


def notify_mission_stop(mission_id: str) -> None:
    """Deliver mission_stop to every agent holding a non-terminal task of
    this mission (called from the sync route context after commit).

    For each CN: direct send on the live connection when one exists,
    otherwise dial a fresh connection — its post-hello dispatch re-sends
    stops for tasks in the "stopping" state. Never raises.
    """
    try:
        dialer = _get_dialer()
        for cn in _mission_stop_targets(mission_id):
            dialer.deliver_stop(cn, mission_id)
    except Exception:
        log.exception("mission %s stop dispatch failed", mission_id)
