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

The mission API notifies this module after committing
(notify_mission_created / notify_mission_stop) — a dispatch failure never
fails an already-committed request. notify_mission_created dispatches an
agent's pending offers DIRECTLY on its live connection when one exists
(same build/commit/revert semantics as the fresh-connection dispatch);
without a live connection it dials, and the fresh connection picks up
pending offers automatically after hello (_pending_offers) — no queue
handoff is needed either way.

Two-phase synchronized start (issue #16): notify_mission_created also
opens the mission's ARM PHASE in the in-memory arm registry
(services/arm_registry.py — accepted CN set + a creation-anchored
capture_arm_timeout_sec timer; no DB schema change). Agents accept and
PREPARE but do not open packet sources; when every host has settled its
arm phase (accepted, or refused — settled negatively) the dialer sends
mission_release (frame 0x16, mTLS-authenticated, not signed —
PROTOCOL.md §3b) to each accepted host's LIVE connection, and at the arm
timeout the partial-arm policy fires instead (release the armed hosts,
fail the rest with detail "did not arm within {N}s"; zero armed hosts
fail the whole mission). Armed = accepted AND a fully established
connection at the release moment — an accepted host whose connection is
gone is not released. The release is one-shot: a failed send is logged
and covered by the agent's own release-timeout abort (the prepared
mission is aborted cleanly with audit mission_release_timeout); a
mission that goes terminal before its release moment drops the arm
entry, and a dialer restart during the arm phase degrades to the orphan
sweep (in-memory bookkeeping, accepted cost). The release moment
TOMBSTONES the entry rather than dropping it (released=True, timer
cancelled) — one arm phase per mission lifetime: _ensure_arm_phase may
re-open the phase ONLY for a mission whose every task is still "pending"
(the post-restart stranded-offer case), never for a mission whose tasks
already progressed (a re-offered reverted task proceeds without a new
arm phase; the agent-side release-timeout abort is its backstop).

Reconnect semantics (PROTOCOL.md sections 2/5): one active NV connection
per agent. On (re)connect NV re-sends ONLY pending offers (task state
"pending" on a dispatchable mission — "pending", or "running" while other
hosts' tasks are still pending, see _pending_offers) and pending stops
(tasks in the NV-internal "stopping" state). Running missions are NEVER
re-offered —
the agent keeps them alive across NV reconnects (watchdog, decision #12)
and re-offering a running mission_id is not in the protocol.

Heartbeat (PROTOCOL.md section 2): while a session is up, NV pings at a
FIXED interval (capture_heartbeat_interval_sec) regardless of inbound
traffic — the agent refreshes its watchdog only on frames RECEIVED FROM
NV (agent/conn.go), so silence-triggered pinging would orphan a healthy
streaming mission. Dead-connection detection is separate from the
cadence: every ping must be answered by a pong (same seq) within
PONG_TIMEOUT_SEC.

Backoff: the reconnect backoff resets ONLY after a CLEAN session (hello
completed, transport closed without a protocol error). An agent error
frame, malformed JSON, an unknown frame type or a ping left unanswered
counts as a FAILED session and keeps the backoff growing — otherwise an
agent that answers every dial with an error frame would be hammered at
the base rate forever. A BUSY-type dial refusal (the agent's error frame
code=busy — its single NV connection slot is taken) is such a failed
attempt for backoff purposes, but it PROVES the agent alive: the status
is left alone (no offline flip, issue #22) until a hello or a probe says
otherwise.

Liveness probe: run() reconnects ONLY while the agent holds active
tasks, so an IDLE agent (no pending/running missions) has no connection
at all and would stay "offline" forever after its last session ended.
DialerThread therefore sweeps every registered agent that has no live
connection and no dispatchable pending offer — INCLUDING agents still
in status "unknown" (issue #15: without a probe the only
unknown->online transition is a real hello on a mission/stop dispatch
dial, which the UI's dispatch-to-online-only gating prevents, so a
freshly enrolled agent could never leave "unknown" without manual DB
surgery) — each capture_agent_probe_interval_sec (<= 0 disables): one
mTLS connection per agent, handshake validated exactly like a real dial
(same CA trust + NV client cert, peer CN check, hello rules — the shared
_verify_peer_identity/_hello_violation helpers), then closed. A probe
never dispatches offers, claims tasks or pings; success marks the agent
online (+ capability sheet refresh) — the automatic unknown->online
transition — while any failure marks the agent offline via a write that
is CONDITIONAL at the DB level (_probe_mark_offline): the status must
not be "unknown" (a failed probe must not flip a not-yet-installed
agent to "offline" — "not deployed yet" is not "down") and last_seen_at
must be NULL or <= the probe's start timestamp, so a connection that
dialed while the probe was in flight can never be superseded by a stale
offline mark (a mission dispatch's own mark_online must win).

Why the probe skips agents with a live connection or a pending offer
(issue #23): the agent accepts exactly ONE NV connection, so a probe
connection occupies that slot for the probe's lifetime — a mission
dispatch dialing concurrently is refused with the agent's busy error
frame and eats a reconnect backoff (RECONNECT_BACKOFF_START_SEC,
doubling, capped) before its offer goes out (field-validated in the
multi-host POC as a major contributor to staggered mission starts). An
agent a mission dial must reach is therefore never probed: a live
connection implies its liveness, and a dispatchable pending offer means
the MISSION dial — not a probe — owns reaching it (every non-busy
failed mission dial marks the agent offline — a busy refusal does not,
see the busy-refusal handling; every hello marks it online, so the
status stays truthful without the probe). For a pending-offer agent
with NO live connection the sweep itself re-kicks that mission dial —
the same _deliver_offers entry point the creation-time notify
(notify_mission_created) triggers. That re-kick is the recovery path
for offers stranded by a backend restart: the notify fired only at
creation and the orphan sweep excludes "pending" tasks, so without it
such an offer would never be dialed again and the agent would keep a
stale status forever (the probe skip alone would BE the permanent
suppression). Both predicates are evaluated FRESH on every sweep — an
idle agent is probed every interval, and once its offer is dispatched /
its mission connection closes, the next sweep resumes probing (no
permanent suppression).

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
import functools
import json
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from sqlalchemy import or_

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
from src.logging import get_logger
from src.services import (
    agent_registry,
    capture_audit,
    capture_ca,
    capture_lifecycle,
    chunk_ingest,
    frame_codec,
    mission_live,
    mission_protocol,
    mission_service,
)
from src.services.arm_registry import ARM_REGISTRY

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
# reset ONLY after a CLEAN session (module docstring) — an error-frame /
# protocol-error close keeps it growing so a misbehaving agent is never
# hammered at the base rate forever.
RECONNECT_BACKOFF_START_SEC = 2.0
RECONNECT_BACKOFF_MAX_SEC = 30.0
# Pong deadline (dead-connection detection, separate from the ping
# cadence): a ping left unanswered for this long ends the session so the
# reconnect loop takes over. Any other received frame also proves the
# pipe alive and clears outstanding pings. Comfortably above the ping
# interval so one slow round trip never kills a healthy connection.
PONG_TIMEOUT_SEC = 10.0
# In-memory last-seen is flushed to the DB at most this often per
# connection (any received frame refreshes the in-memory value).
LAST_SEEN_FLUSH_SEC = 30.0

# Agent-reported task states accepted on mission_status frames
# (PROTOCOL.md section 3). Unknown values are ignored with a warning.
_AGENT_TASK_STATES = (
    mission_service.STARTING_TASK_STATE,
    mission_service.RUNNING_TASK_STATE,
) + mission_service.TERMINAL_TASK_STATES

# The agent's mission_status(failed) detail when a mission_stop or
# mission_release names a mission it does not know (netvisor-agent
# internal/agent/agent.go). Accurate when the offer reached the agent and
# the agent restarted since; misleading when the offer was never dispatched
# (issue #81).
_AGENT_UNKNOWN_MISSION_DETAIL = "mission unknown to this agent (agent restarted?)"
# Distinct task detail for the never-dispatched case (issue #81): the agent
# is right that it never saw the mission, but the cause is NV-side — the
# mission/task state changed before the offer went out — not an agent
# restart.
OFFER_NEVER_DISPATCHED_DETAIL = (
    "offer never dispatched (mission state changed before offer)"
)


# ── Mission state serialization (issue #19) ────────────────────────────

# Every agent-frame handler runs on its own asyncio.to_thread worker with
# its own short-lived DB session and computes the mission AGGREGATE
# (settle_mission) from a read of ALL sibling tasks BEFORE it commits its
# own write. SQLite gives no repeatable reads across sessions, so two
# handlers running concurrently — e.g. two agents' stop confirmations
# arriving together on two connections — can each read the sibling task as
# still non-terminal: both settle the mission as "running" and NEITHER
# reaches _finalize_if_terminal, leaving the mission non-terminal forever
# with every task terminal (field evidence: mission b34c6b35..., both
# tasks "stopped", mission stuck "running", repeated stop requests
# accepted as no-ops). _MISSION_STATE_LOCK serializes the read-modify-
# write-settle cycle of the four frame handlers + the unsent-offer
# revert (the mutators that compute the aggregate), so every aggregate
# is computed from state no other AGGREGATE-COMPUTING handler is
# changing concurrently. The dispatch-side pending→starting flip
# (_pending_offers) mutates task state but never settles, so it stays
# outside the lock; a settle reading around it is transiently stale and
# self-heals on the next handler's settle.
# Reentrant so a decorated helper entering another decorated helper cannot
# self-deadlock.
#
# The orphan sweep's heal path (capture_lifecycle) also computes an
# aggregate OUTSIDE this lock. That is safe without serializing:
# the heal fires only when every task already reads TERMINAL, terminal
# task states are immutable, so both writers compute identical
# aggregates from the same committed rows, and finalize's claim
# (finalized_at IS NULL) is idempotent.
_MISSION_STATE_LOCK = threading.RLock()


def _serialized(fn):
    """Run a mission-state handler under _MISSION_STATE_LOCK (see the
    lock comment above for WHY)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _MISSION_STATE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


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


# ── Shared handshake validation (connection handler + liveness probe) ──


def _tls_context() -> ssl.SSLContext:
    """TLS 1.3 client context: OUR capture CA as the only trust anchor
    + NV's mission client cert (mTLS both directions).

    check_hostname stays False because agent certs are CN-only
    certificates issued from our CSR flow (no SAN dNSName to match);
    the identity check happens explicitly after the handshake by
    comparing the peer certificate CN with the expected agent CN
    (_verify_peer_identity). load_cert_chain needs file paths, so we
    hand it the resolved pair (nv_client_cert_paths): config-provided
    NETVISOR_CAPTURE_DIALER_CERT/KEY when configured (REQUIRED in
    external-CA mode — issue #36), otherwise the persisted
    nv-mission-client files that ensure_nv_client_cert() loaded or wrote.
    """
    ca = capture_ca.get_capture_ca()
    capture_ca.ensure_nv_client_cert()
    cert_path, key_path = capture_ca.nv_client_cert_paths()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(
        cadata=ca.cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    )
    ctx.load_cert_chain(str(cert_path), str(key_path))
    return ctx


async def _verify_peer_identity(
    writer: asyncio.StreamWriter, expected_cn: str
) -> bool:
    """Post-handshake identity check (shared by the connection handler
    and the liveness probe): the peer certificate's CN must EQUAL the
    expected agent CN (the cert chain itself is already verified against
    our CA during the handshake)."""
    ssl_object = writer.get_extra_info("ssl_object")
    peer_der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    if not peer_der:
        log.warning("agent %s presented no peer certificate; closing", expected_cn)
        return False
    peer_cn = _cert_common_name(x509.load_der_x509_certificate(peer_der))
    if peer_cn != expected_cn:
        log.warning(
            "agent %s presented peer CN '%s'; closing (CN mismatch)",
            expected_cn,
            peer_cn,
        )
        return False
    return True


def _hello_violation(message: object, expected_cn: str) -> str | None:
    """The hello-validation rules (PROTOCOL.md section 2) shared by the
    connection handler and the liveness probe so the two paths can never
    drift: the payload must be a JSON object with protocol == 1 and
    agent_id == expected_cn (identity spoofing guard: the agent cert CN
    IS the host identity). Returns None when the hello is acceptable,
    otherwise a short reason ("protocol" | "agent_id") the caller maps
    to its own error frame / log detail.
    """
    if not isinstance(message, dict) or message.get("protocol") != 1:
        return "protocol"
    if message.get("agent_id") != expected_cn:
        return "agent_id"
    return None


def _busy_refusal(payload: bytes) -> dict | None:
    """The agent's BUSY-type connection refusal, parsed from the payload
    of an ERROR frame received as the FIRST frame of a dial (None when
    the payload is anything else).

    Classification (issue #22): the agent accepts exactly ONE active NV
    connection (PROTOCOL.md section 2) and refuses a second concurrent
    one with an error frame code=busy — "agent already has an NV
    connection" (agent.go writeErrorFrame) — then closes. Such a refusal
    PROVES the agent is alive (it answered), so the caller must not treat
    it like a connect failure. Defensive parse: a malformed payload or a
    different error code is NOT a busy refusal and keeps the generic
    non-hello handling (offline flip + bad_request reply).
    """
    try:
        message = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(message, dict) and message.get("code") == "busy":
        return message
    return None


# ── to_thread DB helpers (each opens and closes its own session) ───────


def _get_agent_endpoint(cn: str) -> tuple[str, int] | None:
    """The agent's declared listen endpoint, or None (row gone/missing)."""
    with _db_session() as db:
        agent = agent_registry.get_agent(db, cn)
        if agent is None or not agent.listen_addr or not agent.listen_port:
            return None
        return agent.listen_addr, agent.listen_port


def _agent_probe_targets() -> list[tuple[str, str, int]]:
    """(cn, listen_addr, listen_port) of every registered agent that has
    a listen endpoint — the liveness probe's candidate set (one query
    per sweep instead of one per agent).

    Agents in status "unknown" (the value agent_registry.upsert_agent
    creates rows with) ARE included (issue #15): a valid probe hello
    marks them online — the automatic unknown->online transition an
    installed agent needs, because the only other one is a real hello on
    a mission/stop dispatch dial and the UI blocks dispatch to
    non-online agents (deadlock: a freshly enrolled agent stayed
    "unknown" until someone edited the DB). A FAILED probe must not
    misrepresent "not yet installed" as "down" though: the offline write
    carries a status guard (_probe_mark_offline) that keeps the
    "unknown" status — the not-yet-installed distinction survives.
    """
    with _db_session() as db:
        rows = db.query(CaptureAgent).all()
        return [
            (agent.cn, agent.listen_addr, agent.listen_port)
            for agent in rows
            if agent.listen_addr and agent.listen_port
        ]


def _hello_online(
    cn: str, capabilities: dict | None, hostname: str | None = None
) -> None:
    """A valid hello proves liveness: mark_online (+ capability sheet
    refresh when the hello carries one, + display_hostname when the hello
    carries a non-empty hostname — issue #39)."""
    with _db_session() as db:
        agent_registry.mark_online(db, cn)
        if isinstance(capabilities, dict) or hostname is not None:
            agent_registry.set_capability_sheet(
                db,
                cn,
                capabilities if isinstance(capabilities, dict) else None,
                hostname,
            )
        db.commit()


def _mark_offline(cn: str) -> None:
    """Best-effort offline bookkeeping (row may be gone)."""
    with _db_session() as db:
        agent_registry.mark_offline(db, cn)
        db.commit()


def _probe_mark_offline(cn: str, probe_started_at: datetime) -> bool:
    """Conditional offline write for a FAILED liveness probe.

    Why not a plain offline write: check-then-act cannot make "the
    dispatch's mark_online wins" hold. The loop-thread live-connection
    check happens first, but THIS write runs later on a worker thread —
    in between, a mission dispatch can dial a fresh connection, complete
    its handshake and commit _hello_online; the probe's offline write
    committing LAST would leave a stale "offline" over a live agent.

    The guards therefore live in the UPDATE ITSELF — one statement,
    atomic under SQLite's write serialization. Two conditions must hold
    for the row to be marked offline:

    - status != "unknown" (issue #15): unknown means the CSR was issued
      but the agent has NEVER connected (agent_registry.upsert_agent's
      initial status) — a failed probe of a not-yet-installed agent must
      not misrepresent "not deployed yet" as "down", so the write is
      skipped and the row keeps its "unknown" status (last_seen
      untouched). The unknown->online transition belongs exclusively to
      a validated hello (_hello_online), from the probe or from a
      mission dial alike.

    - last_seen_at IS NULL or <= probe_started_at (the timestamp
      _probe_agent captured BEFORE the probe connection was opened). Any
      real connection attaching after the probe started either

      (a) committed its _hello_online / last_seen refresh BEFORE this
          write runs -> last_seen_at > probe_started_at -> the UPDATE
          matches nothing -> the write is SKIPPED (info log; the live
          connection owns the status), or
      (b) commits AFTER -> its online write is the final state and wins.

    Chunk frames and the session loop's periodic last_seen flush
    (LAST_SEEN_FLUSH_SEC) keep a LIVE session's last_seen fresh, so a
    live session is never flipped by a late probe either.

    Comparison semantics: last_seen_at is stored UTC (every write path
    uses aware-UTC: agent_registry.mark_online / refresh_last_seen /
    set_capability_sheet) and SQLite renders DateTime values as UTC
    wall-clock strings — an aware-UTC bound parameter renders
    identically, so the <= comparison is like-for-like (naive/aware is
    never mixed in Python).

    Returns True when the offline mark was written, False when skipped
    (the agent is still "unknown", a fresher last_seen exists) or when
    the row is gone (agent deleted — no-op, like _mark_offline, whose
    connection-handler semantics this helper deliberately does NOT
    touch).
    """
    with _db_session() as db:
        updated = (
            db.query(CaptureAgent)
            .filter(
                CaptureAgent.cn == cn,
                # A failed probe must not flip a not-yet-installed agent
                # to "offline": "not deployed yet" is not "down" (issue
                # #15). See the docstring's status-guard paragraph.
                CaptureAgent.status != "unknown",
                or_(
                    CaptureAgent.last_seen_at.is_(None),
                    CaptureAgent.last_seen_at <= probe_started_at,
                ),
            )
            .update({"status": "offline"})
        )
        db.commit()
    if updated:
        return True
    # Rowcount 0: the agent is still "unknown", a fresher last_seen
    # superseded the probe, or the agent row was deleted while the probe
    # ran — distinguish for the log only (the skip decision itself
    # already happened inside the UPDATE).
    with _db_session() as db:
        row = db.query(CaptureAgent.cn, CaptureAgent.status).filter_by(cn=cn).first()
    if row is None:
        log.info("probe offline mark for agent %s skipped: agent row gone", cn)
    elif row.status == "unknown":
        log.info(
            "probe offline mark for agent %s skipped: agent never connected "
            "(status unknown stays: not-yet-installed is not down)",
            cn,
        )
    else:
        log.info(
            "probe offline mark for agent %s skipped: superseded by a live "
            "connection (last_seen newer than the probe start)",
            cn,
        )
    return False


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


def _agents_with_pending_offers() -> set[str]:
    """CNs of agents that currently hold a DISPATCHABLE pending offer —
    the same selection _pending_offers dispatches (task state "pending"
    on a mission whose aggregate is "pending", or "running" while other
    hosts' tasks are still pending — the offer race, see _pending_offers),
    as ONE batched read for the whole sweep that builds no envelopes and
    flips no task state.

    Probe predicate (issue #23): the liveness sweep SKIPS the probe for
    these agents and RE-KICKS the mission dispatch instead (see
    _agent_probe_sweep). An agent with a pending offer must be dialed by
    the MISSION path (notify_mission_created -> deliver_offers, or the
    reconnect loop while it holds active tasks); a probe connection
    opened concurrently occupies the agent's single NV connection slot,
    so the mission dial is refused with the busy error frame and eats a
    reconnect backoff before its offer goes out. The mission path owns
    such an agent's status anyway (every non-busy failed dial marks it
    offline — a busy refusal does not; every hello marks it online), so
    skipping the probe costs nothing:
    the agent is reached by the mission dial, not blocked by a probe.

    Evaluated FRESH on every sweep (a plain SELECT, no state kept): once
    the offer is dispatched the task leaves "pending", and once the
    mission connection closes with no active tasks left the next sweep
    probes the agent again. No permanent suppression — and for the
    post-restart stranded state (pending offer, no live connection, the
    creation-time notify long gone) the sweep's re-kick of the mission
    dispatch is what eventually delivers the offer at all."""
    with _db_session() as db:
        rows = (
            db.query(CaptureMissionTask.agent_cn)
            .join(CaptureMission, CaptureMissionTask.mission_id == CaptureMission.id)
            .filter(
                CaptureMissionTask.state == mission_service.PENDING_TASK_STATE,
                CaptureMission.state.in_(
                    (
                        mission_service.PENDING_TASK_STATE,
                        mission_service.RUNNING_TASK_STATE,
                    )
                ),
            )
            .all()
        )
        return {row[0] for row in rows}


def _pending_offers(cn: str) -> list[tuple[str, dict]]:
    """Build + persist dispatch of every pending offer for this agent.

    Pending = task state "pending" on a DISPATCHABLE mission: the mission
    aggregate is "pending" (nothing started yet) or "running" (another
    host already accepted — the offer race, see the inline comment below).
    Terminal missions (completed/stopped/orphaned/failed) are never
    dispatched, and a user stop leaves no pending tasks behind
    (stop_mission flips every non-terminal task to "stopping"). Each task
    flips to "starting" with an audit row BEFORE the frame is sent
    (single commit) — an NV crash between commit and send leaves a
    "starting" task, which is only ever un-stuck by agent frames, never
    re-offered (matches the no-re-offer rule for reconnects).

    Returns (mission_id, envelope) pairs IN ORDER; the caller sends them
    one by one and reverts the tasks whose send failed back to "pending"
    (_revert_unsent_offers) so a dropped connection can never strand a
    task in "starting".
    """
    with _db_session() as db:
        # Offer race (issue #9): the FIRST agent to accept flips the
        # mission aggregate to "running" (mission_accept -> settle_mission
        # -> compute_mission_state: "running" as soon as ANY task is
        # starting/running/stopping). Filtering the mission state on
        # "pending" alone would then strand the OTHER hosts' still-pending
        # tasks forever — their fresh connections find no dispatchable
        # offer, and nothing ever re-offers (the orphan sweep excludes
        # "pending" tasks; only a user stop un-sticks them, via
        # "stopping" → agent frame or the sweep).
        # A "running" mission is therefore dispatchable for hosts that
        # have not been offered yet. Accepted/dispatched tasks leave
        # "pending" immediately (the dispatch flip below, the accept flip
        # in _handle_mission_accept), so an accepted task is not
        # re-offered through the normal flow. The one revert race is
        # closed on #19: _revert_unsent_offers runs under the mission
        # state lock and re-checks every task, so it never flips a task
        # whose offer the agent already accepted (no stale re-offer of an
        # accepted mission; dispatch itself runs under the dispatch lock,
        # not this one — the residual dispatch-vs-revert window is
        # recoverable via the accept's pending→starting path).
        # Terminal mission aggregates stay excluded.
        rows = (
            db.query(CaptureMissionTask, CaptureMission, User)
            .join(CaptureMission, CaptureMissionTask.mission_id == CaptureMission.id)
            .join(User, CaptureMission.owner_user_id == User.id)
            .filter(
                CaptureMissionTask.agent_cn == cn,
                CaptureMissionTask.state == mission_service.PENDING_TASK_STATE,
                CaptureMission.state.in_(
                    (
                        mission_service.PENDING_TASK_STATE,
                        mission_service.RUNNING_TASK_STATE,
                    )
                ),
            )
            .all()
        )
        dispatch: list[tuple[str, dict]] = []
        armed: set[str] = set()
        for task, mission, owner in rows:
            if mission.id not in armed:
                armed.add(mission.id)
                # Two-phase start (issue #16): the arm phase is normally
                # registered at mission creation (notify_mission_created).
                # It is IN-MEMORY, so a dialer reset / backend restart
                # loses it — the recovery re-kick that dispatches the
                # stranded offer re-opens the arm phase here, with the
                # timer anchored at THIS dispatch (the creation-time
                # anchor is unrecoverable). Without this, an offer
                # dispatched after a restart would be accepted by the
                # agent and then never released (the accept records
                # nothing, all-settled never fires) — the task would sit
                # in "starting" until the orphan sweep reaps it.
                _ensure_arm_phase(mission)
            payload = mission_protocol.build_mission_payload(
                task.filter_json,
                mission_id=mission.id,
                host=task.agent_cn,  # host == agent identity (its cert CN)
                owner=owner.username,  # NV user from the JWT (PROTOCOL.md §3)
                reason=mission.reason,
                interfaces=task.interfaces,
                duration_sec=mission.requested_duration_sec,
                # The per-host slice of the mission's byte budget (#29):
                # one task per host, so the task count IS the host count.
                host_count=len(mission.tasks),
            )
            envelope = mission_protocol.build_mission_envelope(payload)
            task.state = mission_service.STARTING_TASK_STATE
            capture_audit.record_audit(
                db,
                "mission_offered",
                mission_id=mission.id,
                agent_cn=cn,
                detail={"key_id": envelope["key_id"]},
            )
            dispatch.append((mission.id, envelope))
        if dispatch:
            db.commit()
        return dispatch


def _offer_ever_dispatched(db, cn: str, mission_id: str) -> bool:
    """True when an offer for (cn, mission_id) was EVER dispatched: the
    dispatch writes one "mission_offered" audit row per offer in the same
    commit that flips the task to "starting" (_pending_offers), so a
    missing row proves NO offer frame was ever sent to this agent — the
    diagnostic split of issue #81."""
    return (
        db.query(CaptureAudit.id)
        .filter(
            CaptureAudit.action == "mission_offered",
            CaptureAudit.mission_id == mission_id,
            CaptureAudit.agent_cn == cn,
        )
        .first()
        is not None
    )


def _offer_reached_agent(db, cn: str, mission_id: str) -> bool:
    """True when an accept for (cn, mission_id) was already processed
    AFTER the latest dispatch of the same pair (issue #19).

    The dispatch writes a "mission_offered" audit row per task in the
    same commit that flips the task to "starting"; the accept handler
    writes a "mission_accepted" row for EVERY accept frame it processes
    (the idempotent starting->starting confirmation included). So an
    accept row newer than the latest offered row proves the offer of the
    current dispatch attempt reached the agent even though its send
    raised (partial delivery) — reverting such a task would clobber an
    accepted mission and the next reconnect would re-offer it (an agent
    refusal there fails the task mid-capture). Both writers run under
    _MISSION_STATE_LOCK, so the answer cannot change between the check
    and the revert."""
    last_offered = (
        db.query(CaptureAudit.id)
        .filter(
            CaptureAudit.action == "mission_offered",
            CaptureAudit.mission_id == mission_id,
            CaptureAudit.agent_cn == cn,
        )
        .order_by(CaptureAudit.id.desc())
        .first()
    )
    if last_offered is None:
        return False
    accepted = (
        db.query(CaptureAudit.id)
        .filter(
            CaptureAudit.action == "mission_accepted",
            CaptureAudit.mission_id == mission_id,
            CaptureAudit.agent_cn == cn,
            CaptureAudit.id > last_offered[0],
        )
        .first()
    )
    return accepted is not None


@_serialized
def _revert_unsent_offers(cn: str, mission_ids: list[str]) -> None:
    """Send-failure path of the dispatch: tasks flipped to "starting" by
    _pending_offers whose offer frame never made it onto the wire go back
    to "pending", so the reconnect loop re-offers them (an NV-side send
    error must never strand a task in "starting" — nothing else ever
    retries a "starting" task and the mission aggregate would stay active
    forever).

    Runs under _MISSION_STATE_LOCK and re-checks every candidate against
    the audit trail (issue #19): a task whose offer was already ANSWERED
    — an accept processed after this attempt's mission_offered row —
    stays "starting" (the agent genuinely took it; reverting it would
    re-offer an accepted mission). Tasks without such an accept are
    reverted to "pending". After any revert the affected missions are
    RE-SETTLED in the same transaction so the aggregate reflects the
    revert (e.g. a mission whose only active task just went back to
    "pending" drops out of "running" instead of staying stale), and a
    state change is published to the live feed."""
    if not mission_ids:
        return
    with _db_session() as db:
        rows = (
            db.query(CaptureMissionTask)
            .filter(
                CaptureMissionTask.agent_cn == cn,
                CaptureMissionTask.mission_id.in_(mission_ids),
                CaptureMissionTask.state == mission_service.STARTING_TASK_STATE,
            )
            .all()
        )
        reverted: list[str] = []
        skipped: list[str] = []
        settled: dict[str, tuple[str, str]] = {}  # mission_id -> (before, after)
        for task in rows:
            if _offer_reached_agent(db, cn, task.mission_id):
                # The agent's accept was processed while the failed send
                # was still in flight: the task is genuinely taken.
                skipped.append(task.mission_id)
                continue
            task.state = mission_service.PENDING_TASK_STATE
            reverted.append(task.mission_id)
            mission = task.mission
            before = mission.state
            mission_service.settle_mission(mission)
            settled[task.mission_id] = (before, mission.state)
        if skipped:
            log.info(
                "offer revert skipped: agent %s already accepted mission(s) %s",
                cn,
                ", ".join(skipped),
            )
        if not reverted:
            return
        db.commit()
    published = [
        (mission_id, state)
        for mission_id, (before, state) in settled.items()
        if state != before
    ]
    log.warning(
        "reverted %d unsent offer(s) to pending for agent %s: %s",
        len(reverted),
        cn,
        ", ".join(reverted),
    )
    for mission_id, state in published:
        mission_live.publish_status(mission_id, state)


# ── Two-phase synchronized start: the arm phase (issue #16) ────────────
#
# Flow (PROTOCOL.md §3b, frozen decisions #1/#3/#4/#5): NV offers to every
# host (unchanged dispatch); each agent ACCEPTS and PREPARES (filter +
# buffer) but does NOT open packet sources; when every task has settled its
# arm phase — accepted, or refused (settled negatively: a refused host can
# never arm, so waiting for the arm timeout would only delay the healthy
# hosts' release for no benefit) — NV sends mission_release to the armed
# agents and they open capture. At capture_arm_timeout_sec (timer anchored
# at mission CREATION) the partial-arm policy fires instead: release the
# armed ones, fail the rest with detail "did not arm within {N}s"; zero
# armed hosts fail the whole mission.
#
# Bookkeeping is the in-memory ARM_REGISTRY (arm_registry.py; no DB schema
# change). The release moment is claimed exactly once (released flag under
# the registry lock) so the all-settled trigger and the arm-timeout timer
# can never both fire.


def _maybe_arm_release(mission_id: str, cn: str) -> None:
    """Record a processed mission_accept on the arm registry and, when it
    settled the last outstanding host, trigger the release. Called from the
    accept handler's worker thread AFTER its DB commit; never blocks (the
    release itself is scheduled onto the dialer loop fire-and-forget)."""
    try:
        if not ARM_REGISTRY.record_accept(mission_id, cn):
            return
    except Exception:
        log.exception("arm-phase accept recording failed for mission %s", mission_id)
        return
    log.info(
        "mission %s fully armed (agent %s was last): scheduling release",
        mission_id,
        cn,
    )
    _schedule_release(mission_id, "all_armed")


def _maybe_arm_settle_refused(mission_id: str, cn: str) -> None:
    """Record a processed mission_refuse on the arm registry: the host can
    never arm, so its arm phase is settled NEGATIVELY — when the remaining
    hosts have all accepted, the release fires without waiting for the arm
    timeout (the timeout would release exactly the same set, just later).
    Never raises."""
    try:
        if not ARM_REGISTRY.record_refuse(mission_id, cn):
            return
    except Exception:
        log.exception("arm-phase refuse recording failed for mission %s", mission_id)
        return
    log.info(
        "mission %s arm phase settled by a refusal (agent %s): scheduling "
        "release for the armed hosts",
        mission_id,
        cn,
    )
    _schedule_release(mission_id, "all_settled_refused")


def _schedule_release(mission_id: str, cause: str) -> None:
    """Fire-and-forget release trigger from a frame-handler worker thread.
    Never raises: a failed schedule leaves the mission armed until the arm
    timeout (whose own failure path degrades to the orphan sweep)."""
    try:
        dialer = _get_dialer()
    except Exception:
        log.exception("dialer unavailable; cannot release mission %s", mission_id)
        return
    dialer.schedule_release(mission_id, cause)


def _ensure_arm_phase(mission: CaptureMission) -> None:
    """Lazy arm-phase (re-)registration at dispatch time (see the
    _pending_offers comment for WHY).

    INVARIANT (issue #16 spec review): ONE arm phase per mission
    lifetime. Re-opening is allowed ONLY when the mission demonstrably
    never progressed: EVERY task still reads "pending" — the legitimate
    post-restart case (a stranded offer whose dispatch never flipped it,
    or a send-failure revert; the creation-time registry entry is
    unrecoverable in-memory). A mission with ANY starting/running/
    stopping/terminal task has already HAD its arm phase (the entry was
    consumed and tombstoned at the release moment, or lost to a
    restart): re-offering a reverted task then proceeds WITHOUT a new
    arm phase — its release was already decided, and if the release
    never reached the agent, the documented agent-side release-timeout
    abort (PROTOCOL.md §3b) is the backstop, exactly the lost-release
    recovery story. Re-arming such a mission would let a fresh arm
    timeout fail ALREADY-RUNNING captures ("did not arm within {N}s"
    against live missions) — a data-loss/mission-kill hazard.

    No-op while an entry exists (open phase or tombstone); idempotent
    under concurrent dispatches (register returns None for the loser).
    Never raises."""
    try:
        if ARM_REGISTRY.get(mission.id) is not None:
            return
        tasks = list(mission.tasks)
        if not tasks or any(
            task.state != mission_service.PENDING_TASK_STATE for task in tasks
        ):
            return
        cns = list(dict.fromkeys(task.agent_cn for task in tasks))
        _get_dialer().register_arm_phase(mission.id, cns)
    except Exception:
        log.exception(
            "arm-phase re-registration failed for mission %s", mission.id
        )


@_serialized
def _prepare_mission_release(
    mission_id: str,
    accepted: frozenset[str],
    live: list[str],
    cause: str,
    arm_timeout: int,
) -> dict:
    """The release moment's DB bookkeeping (runs on a to_thread worker,
    under the mission-state lock like every aggregate-computing mutator).

    - tasks whose agent has a LIVE connection at this moment are RELEASE
      candidates (their mission_released audit row is written here — the
      release DECISION moment; a send that fails afterwards is logged and
      covered by the agent's own release-timeout abort, see the dialer's
      release-send note);
    - every OTHER non-terminal, non-stopping task is NOT armed (never
      accepted, or accepted but connectionless at this moment — the
      documented reading: armed = accepted AND connection live at release
      time) and fails with detail "did not arm within {N}s";
    - "stopping" tasks (a user stop in flight) are left to the stop flow
      (frozen decision #5: no release to hosts that never accepted, and a
      stopping host is not failed by the arm policy either);
    - terminal tasks (refused earlier, already settled) are untouched.

    When nothing is released (zero armed) every touched task fails, the
    aggregate settles to "failed" and the mission finalizes (no capture
    data — finalized without a session, the standard empty path).

    Returns {"release": [cn...], "failed": [cn...], "terminal": bool}.
    """
    detail_text = f"did not arm within {arm_timeout}s"
    with _db_session() as db:
        mission = db.query(CaptureMission).filter_by(id=mission_id).first()
        if mission is None:
            ARM_REGISTRY.drop(mission_id)
            return {"release": [], "failed": [], "terminal": True}
        if mission.state in mission_service.TERMINAL_TASK_STATES:
            # Terminal before the release moment (a stop, refusals, agent
            # frames won the race): nothing to release, nothing to fail.
            ARM_REGISTRY.drop(mission_id)
            return {"release": [], "failed": [], "terminal": True}
        release: list[str] = []
        failed: list[str] = []
        for task in mission.tasks:
            if (
                task.state in mission_service.TERMINAL_TASK_STATES
                or task.state == mission_service.STOPPING_TASK_STATE
            ):
                continue
            if task.agent_cn in live:
                release.append(task.agent_cn)
                capture_audit.record_audit(
                    db,
                    "mission_released",
                    mission_id=mission.id,
                    agent_cn=task.agent_cn,
                    detail={"cause": cause},
                )
                continue
            task.state = "failed"
            stats = dict(task.agent_stats or {})
            stats["detail"] = detail_text
            task.agent_stats = stats
            capture_audit.record_audit(
                db,
                "mission_arm_timeout",
                mission_id=mission.id,
                agent_cn=task.agent_cn,
                detail={
                    "accepted": task.agent_cn in accepted,
                    "timeout_sec": arm_timeout,
                    "cause": cause,
                },
            )
            failed.append(task.agent_cn)
        if failed:
            mission_service.settle_mission(mission)
        db.commit()
        state = mission.state
        terminal = state in mission_service.TERMINAL_TASK_STATES
        session_id = _finalize_if_terminal(mission) if failed else None
    if failed:
        mission_live.publish_status(
            mission_id,
            state,
            f"did not arm within {arm_timeout}s: {', '.join(failed)}",
        )
        if session_id:
            mission_live.publish_status(
                mission_id, state, f"session {session_id}"
            )
        log.warning(
            "mission %s arm timeout (%s): failed %s, releasing %s",
            mission_id,
            cause,
            ", ".join(failed) or "-",
            ", ".join(release) or "-",
        )
    else:
        log.info(
            "mission %s release (%s): releasing %s",
            mission_id,
            cause,
            ", ".join(release),
        )
    return {"release": release, "failed": failed, "terminal": terminal}


def _pending_stops(cn: str) -> list[str]:
    """Mission ids of this agent's tasks in the NV-internal "stopping"
    state (stop-across-reconnect + the notify path when the connection
    was down). NOT for running missions in general.

    Slice 4: a "stopping" task whose agent can no longer confirm (the
    agent orphans unknown/orphaned missions with an audit event only —
    PROTOCOL.md section 3, no status frame) is un-stuck by the orphan
    sweep (services/capture_lifecycle.run_orphan_sweep) once the agent
    connection has been down beyond capture_orphan_threshold_sec; the
    re-send below keeps trying on every live reconnect until then.
    """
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


# Counters carried by mission_status / mission_complete frames that are
# persisted on the task (agent_stats) and reconciled on completion
# (PROTOCOL.md section 3). Non-int / bool values are ignored.
_COUNTER_KEYS = (
    "packets",
    "bytes",
    "chunks_sent",
    "chunks_acked",
    "chunks_buffered",
    "chunks_dropped",
)


def _frame_has_counters(message: dict) -> bool:
    """True when the frame carries at least one integer counter."""
    return any(
        isinstance(message.get(key), int) and not isinstance(message.get(key), bool)
        for key in _COUNTER_KEYS
    )


def _record_agent_counters(task: CaptureMissionTask, message: dict) -> None:
    """Merge the frame's counters into the task's agent_stats (the
    per-host detail the mission API serves; latest report wins per key)."""
    stats = dict(task.agent_stats or {})
    for key in _COUNTER_KEYS:
        value = message.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            stats[key] = value
    if message.get("detail"):
        stats["detail"] = str(message["detail"])
    task.agent_stats = stats


def _reconcile_counters(db, cn: str, mission_id: str, message: dict) -> None:
    """Reconcile the agent's closing counters against NV's own chunk
    state (slice 4): chunks_dropped > 0 gets its own audit row with the
    count; a chunks_sent mismatch vs the chunks NV actually stored is
    logged + flagged but NEVER blocks anything (the shortfall is audited
    by the finalizer's detail either way)."""
    agent_sent = message.get("chunks_sent")
    agent_dropped = message.get("chunks_dropped")
    nv_stored = (
        db.query(CaptureChunk.id)
        .filter(CaptureChunk.mission_id == mission_id, CaptureChunk.agent_cn == cn)
        .count()
    )
    if isinstance(agent_dropped, int) and not isinstance(agent_dropped, bool):
        if agent_dropped > 0:
            capture_audit.record_audit(
                db,
                "agent_chunks_dropped",
                mission_id=mission_id,
                agent_cn=cn,
                detail={
                    "count": agent_dropped,
                    "chunks_sent": agent_sent if isinstance(agent_sent, int) else None,
                    "nv_chunks_stored": nv_stored,
                },
            )
            log.warning(
                "agent %s dropped %d chunk(s) for mission %s",
                cn,
                agent_dropped,
                mission_id,
            )
    if isinstance(agent_sent, int) and not isinstance(agent_sent, bool):
        if agent_sent != nv_stored:
            log.warning(
                "counter mismatch for mission %s (agent %s): agent chunks_sent=%d, "
                "NV stored %d (never blocks; shortfall audited at finalization)",
                mission_id,
                cn,
                agent_sent,
                nv_stored,
            )


def _finalize_if_terminal(mission: CaptureMission, *, retry: bool = False) -> str | None:
    """Finalize the mission when ALL its tasks are terminal (slice 4) and
    return the created session id (None otherwise). NEVER raises: a
    finalization failure is logged + audited and the mission stays
    terminal-but-unfinalized for the sweep's retry scan. Runs on the
    handler's worker thread (asyncio.to_thread) — never on the session
    loop; the merge/parse cost of one mission is bounded by its size cap."""
    if mission.state not in mission_service.TERMINAL_TASK_STATES:
        return None
    return capture_lifecycle.finalize_terminal_mission(mission.id, retry=retry)


@_serialized
def _handle_mission_accept(cn: str, mission_id) -> None:
    """mission_accept: the agent TOOK the mission — the task moves to
    "starting" (mission.started_at stamped once, aggregate recomputed, an
    audit row appended per accept frame). The dispatch already flipped the
    task to "starting" BEFORE the offer went out (_pending_offers), so the
    accept is usually a state-idempotent CONFIRMATION; the agent's
    mission_status frames then promote starting -> running naturally. Only
    a task still "pending" (its send failed and was reverted to pending,
    yet the envelope still reached the agent) is flipped here."""
    with _db_session() as db:
        task = _find_task(db, cn, mission_id)
        if task is None:
            log.warning(
                "mission_accept for unknown task (agent %s, mission %s)", cn, mission_id
            )
            return
        if task.state not in (
            mission_service.PENDING_TASK_STATE,
            mission_service.STARTING_TASK_STATE,
        ):
            # Terminal / stopping / already running: the accept cannot
            # apply (an out-of-order replay is silently idempotent for a
            # task a status frame already promoted).
            log.warning(
                "mission_accept ignored: task (agent %s, mission %s) in state %s",
                cn,
                mission_id,
                task.state,
            )
            return
        accepted_from_pending = task.state == mission_service.PENDING_TASK_STATE
        task.state = mission_service.STARTING_TASK_STATE
        mission = task.mission
        if mission.started_at is None:
            mission.started_at = datetime.now(UTC)
        mission_service.settle_mission(mission)
        capture_audit.record_audit(
            db, "mission_accepted", mission_id=mission.id, agent_cn=cn
        )
        db.commit()
        if accepted_from_pending:
            # Only a real state flip changes the aggregate worth
            # publishing; the usual starting->starting confirmation does
            # not move anything.
            mission_live.publish_status(mission.id, mission.state)
        log.info("mission %s accepted by agent %s", mission.id, cn)
        # Two-phase start: the agent PREPARED (it does not open capture
        # before the release frame). Recording the accept may settle the
        # arm phase and trigger the release (fire-and-forget).
        _maybe_arm_release(mission.id, cn)


@_serialized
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
        mission_service.settle_mission(mission)
        # Slice 4: persist the refusal on the task (served through
        # MissionTaskOut.detail) and finalize when the refusal made every
        # task terminal (a failed mission has no capture data — the
        # finalizer stamps it finished without a session).
        refuse_stats = {"refuse_code": str(code)}
        if detail is not None:
            refuse_stats["refuse_detail"] = str(detail)
        task.agent_stats = dict(task.agent_stats or {}, **refuse_stats)
        capture_audit.record_audit(
            db,
            "mission_refused",
            mission_id=mission.id,
            agent_cn=cn,
            detail={"code": code, "detail": detail},
        )
        db.commit()
        session_id = _finalize_if_terminal(mission)
        finalize_detail = f"session {session_id}" if session_id else None
        mission_live.publish_status(
            mission.id, mission.state, str(code) or finalize_detail
        )
        log.warning(
            "mission %s refused by agent %s (code=%s)%s",
            mission.id,
            cn,
            code,
            f" -> {finalize_detail}" if finalize_detail else "",
        )
        # Two-phase start: a refusal settles the host's arm phase
        # negatively (it can never arm); when the remaining hosts have all
        # accepted this releases them without waiting for the arm timeout.
        # A mission that went terminal here drops its arm entry outright.
        if mission.state in mission_service.TERMINAL_TASK_STATES:
            ARM_REGISTRY.drop(mission.id)
        else:
            _maybe_arm_settle_refused(mission.id, cn)


@_serialized
def _handle_mission_status(cn: str, mission_id, message: dict) -> None:
    """mission_status: map the agent state onto the task ONLY when it
    differs (idempotent — no audit spam for repeated progress reports).

    Downgrade guards: forward progress is never undone by a stale or
    bogus frame — terminal tasks accept nothing, a task with a stop in
    flight ("stopping") accepts only a terminal confirmation, and
    "starting" is accepted only while the task is pending/starting (a
    "starting" status for a task already promoted to "running" is bogus
    and would downgrade the task and emit a bogus audit transition).
    """
    state = message.get("state")
    detail = message.get("detail")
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
            # Idempotent on the state (the agent's post-accept
            # status(running) is routine — PROTOCOL.md section 3 sends a
            # status on every transition) but the frame can still carry
            # ADVANCING counters: harvest them without an audit row.
            if _frame_has_counters(message):
                _record_agent_counters(task, message)
                db.commit()
            return
        if task.state in mission_service.TERMINAL_TASK_STATES:
            log.warning(
                "mission_status ignored: task (agent %s, mission %s) already "
                "terminal (%s)",
                cn,
                mission_id,
                task.state,
            )
            return
        if task.state == mission_service.STOPPING_TASK_STATE and state not in (
            mission_service.TERMINAL_TASK_STATES
        ):
            log.warning(
                "mission_status ignored: stop in flight for task (agent %s, "
                "mission %s); agent reported %s",
                cn,
                mission_id,
                state,
            )
            return
        if state == mission_service.STARTING_TASK_STATE and task.state not in (
            mission_service.PENDING_TASK_STATE,
            mission_service.STARTING_TASK_STATE,
        ):
            log.warning(
                "mission_status ignored: bogus downgrade to starting for task "
                "(agent %s, mission %s) in state %s",
                cn,
                mission_id,
                task.state,
            )
            return
        previous = task.state
        # Issue #81: "mission unknown to this agent (agent restarted?)" is
        # the agent's answer to a stop/release for a mission it never saw.
        # That wording is misleading when the offer was NEVER dispatched:
        # the agent never saw the mission because NV-side state changed
        # before the offer went out (e.g. the user stopped the task while
        # the agent was unreachable), not because the agent restarted.
        # Record a distinct detail and log the context; when an offer WAS
        # dispatched the agent's own detail stands.
        if (
            state == "failed"
            and detail == _AGENT_UNKNOWN_MISSION_DETAIL
            and not _offer_ever_dispatched(db, cn, mission_id)
        ):
            log.warning(
                "agent %s reported mission %s unknown, but its offer was "
                "never dispatched (task was %s, mission is %s, no "
                "mission_offered audit row); recording %r instead of the "
                "agent detail",
                cn,
                mission_id,
                previous,
                task.mission.state,
                OFFER_NEVER_DISPATCHED_DETAIL,
            )
            detail = OFFER_NEVER_DISPATCHED_DETAIL
            recorded_message = {**message, "detail": detail}
        else:
            recorded_message = message
        _record_agent_counters(task, recorded_message)
        task.state = state
        # A terminal "stopped" for a task with the USER stop in flight
        # ("stopping") is the stop CONFIRMATION: flag the task so
        # compute_mission_state aggregates the mission as "completed"
        # (the operator ended the capture on purpose), and record the
        # provenance in the audit detail.
        user_stop_confirmed = (
            previous == mission_service.STOPPING_TASK_STATE and state == "stopped"
        )
        if user_stop_confirmed:
            task.stopped_by_user = True
        mission = task.mission
        mission_service.settle_mission(mission)
        capture_audit.record_audit(
            db,
            "mission_status",
            mission_id=mission.id,
            agent_cn=cn,
            detail={
                "state": state,
                "detail": detail,
                **(
                    {"agent_status": state, "user_stop": True}
                    if user_stop_confirmed
                    else {}
                ),
            },
        )
        db.commit()
        # Slice 4: a status frame can be the stop CONFIRMATION (§3
        # graceful stop: the agent reports "stopped" after flushing the
        # partial chunk) — when that makes every task terminal, finalize
        # the mission into its standard session before publishing so the
        # terminal status event carries the session id.
        session_id = _finalize_if_terminal(mission)
        finalize_detail = f"session {session_id}" if session_id else None
        mission_live.publish_status(
            mission.id, mission.state, detail or finalize_detail
        )
        if finalize_detail and detail:
            mission_live.publish_status(mission.id, mission.state, finalize_detail)
        log.info(
            "mission %s task (agent %s): %s -> %s%s",
            mission.id,
            cn,
            previous,
            state,
            f" -> {finalize_detail}" if finalize_detail else "",
        )
        # Two-phase start bookkeeping: a mission that went terminal before
        # its release moment (a stop confirmation, an orphaned task) must
        # drop its arm entry so the pending arm timer no-ops.
        if mission.state in mission_service.TERMINAL_TASK_STATES:
            ARM_REGISTRY.drop(mission.id)


@_serialized
def _handle_mission_complete(cn: str, mission_id, message: dict) -> None:
    """mission_complete: the FINAL message of a finished mission —
    terminal transition per the state machine, closing counters persisted
    on the task (agent_stats, queryable for the UI), reconciliation
    against NV's own chunk state, audit row, and — when this was the
    mission's last terminal task — FINALIZATION into a standard session
    (slice 4). A "stopped" complete that confirms a USER-initiated stop
    (the task was in the NV-internal "stopping" state) flags the task
    (stopped_by_user) so the aggregate reads "completed". Idempotent: an
    already-terminal task ignores a duplicate complete (no second audit
    row, no second finalize attempt)."""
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
        if task.state in mission_service.TERMINAL_TASK_STATES:
            log.warning(
                "mission_complete ignored: task (agent %s, mission %s) already %s",
                cn,
                mission_id,
                task.state,
            )
            return
        # The complete frame can be the FIRST terminal report (no prior
        # terminal mission_status reached NV). When it confirms a stop the
        # USER requested (the task was in the NV-internal "stopping"
        # state), flag the task so compute_mission_state aggregates the
        # mission as "completed" (the operator ended the capture on
        # purpose), and record the provenance in the audit detail.
        previous = task.state
        _record_agent_counters(task, message)
        task.state = state
        user_stop_confirmed = (
            previous == mission_service.STOPPING_TASK_STATE and state == "stopped"
        )
        if user_stop_confirmed:
            task.stopped_by_user = True
        mission = task.mission
        mission_service.settle_mission(mission)
        detail: dict = {"state": state}
        if user_stop_confirmed:
            detail["agent_status"] = state
            detail["user_stop"] = True
        if message.get("detail"):
            detail["detail"] = str(message["detail"])
        for key in ("packets", "bytes", "chunks_sent", "chunks_dropped"):
            value = message.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                detail[key] = value
        capture_audit.record_audit(
            db, "mission_complete", mission_id=mission.id, agent_cn=cn, detail=detail
        )
        _reconcile_counters(db, cn, mission.id, message)
        db.commit()
        # Slice 4: last terminal task -> merge the chunks into a standard
        # session (blocking work, but this handler already runs on a
        # to_thread worker; the session id rides along in the published
        # detail). Failure never breaks the state transition: the sweep's
        # retry scan picks the mission up.
        session_id = _finalize_if_terminal(mission)
        finalize_detail = f"session {session_id}" if session_id else None
        agent_detail = str(message.get("detail") or "")
        details = [d for d in (agent_detail, finalize_detail) if d]
        mission_live.publish_status(
            mission.id, mission.state, "; ".join(details) or None
        )
        log.info(
            "mission %s complete (agent %s): %s%s",
            mission.id,
            cn,
            state,
            f" -> {finalize_detail}" if finalize_detail else "",
        )
        # Two-phase start bookkeeping: same terminal-before-release drop
        # as the status handler above.
        if mission.state in mission_service.TERMINAL_TASK_STATES:
            ARM_REGISTRY.drop(mission.id)


# ── Connection handler ─────────────────────────────────────────────────


class _ConnectionEnded(Exception):
    """Internal: the connection task must end (agent row gone/endpoint
    missing) — not an error, just control flow out of _run_once."""


class _SessionFailed(Exception):
    """Internal: the session ended abnormally — an agent error frame, a
    protocol violation (malformed JSON, non-object JSON, unknown frame
    type) or a ping left unanswered past PONG_TIMEOUT_SEC. NOT a clean
    session end: the reconnect backoff must NOT reset (module docstring,
    PROTOCOL.md section 2)."""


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
        # Outstanding pings: seq -> monotonic pong deadline (sent_at +
        # PONG_TIMEOUT_SEC). Any non-pong frame from the agent clears
        # them — it proves the pipe alive (dead-connection detection
        # only has to cover the silent half-open case).
        self._pings_outstanding: dict[int, float] = {}
        self._pong_mismatches = 0
        self._last_seen: datetime | None = None
        self._chunks_seen = 0
        self._writer: asyncio.StreamWriter | None = None  # live while connected
        # True only once the handshake is complete AND the fresh-connection
        # dispatch has claimed every pending offer — the window in which
        # direct sends (deliver_offers / deliver_stop) may use the live
        # connection. A direct send outside this window would either race
        # the fresh dispatch or emit a frame before the agent's hello has
        # been answered; anything missed here is re-covered by the next
        # fresh dispatch (_pending_offers / _pending_stops).
        self._session_live = False
        # Serializes offer DISPATCHES on this connection (fresh-connection
        # dispatch in _run_once and direct sends in send_pending_offers):
        # two concurrent _pending_offers runs could both see a task still
        # "pending" and both flip+send it — one claim per task, ever.
        self._offer_dispatch_lock = asyncio.Lock()
        # Set while the LATEST dial attempt was refused by the agent with
        # its busy error frame (code=busy, classified in _handle_hello):
        # the refusal proves the agent alive, so run() skips the offline
        # bookkeeping for that attempt (issue #22). Reset at the top of
        # every reconnect attempt so only the latest attempt's outcome
        # decides (a busy refusal must never suppress a LATER genuine
        # failure's offline mark, nor outlive a successful session).
        self._busy_refused = False

    async def run(self) -> None:
        backoff = RECONNECT_BACKOFF_START_SEC
        try:
            while True:
                # Only the LATEST dial attempt's outcome may suppress the
                # offline bookkeeping (below and in the finally).
                self._busy_refused = False
                try:
                    completed_session = await self._run_once()
                except _ConnectionEnded:
                    break
                except asyncio.CancelledError:
                    raise
                except _SessionFailed as exc:
                    # Protocol error / pong timeout: a FAILED session —
                    # the backoff keeps growing (no reset below).
                    log.warning(
                        "session with agent %s failed: %s", self.cn, exc
                    )
                    completed_session = False
                except Exception:
                    log.exception("connection to agent %s failed", self.cn)
                    completed_session = False
                # The connection dropped (gracefully or not): offline
                # bookkeeping before the reconnect decision — SKIPPED
                # after a BUSY-type dial refusal (issue #22): the agent
                # answered with error code=busy, so it is alive and its
                # status is not this failed dial's to flip; the backoff
                # retry below re-offers once the conflicting connection
                # closes (the probe-hold collision itself is issue #23).
                if not self._busy_refused:
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(_mark_offline, self.cn)
                if completed_session:
                    backoff = RECONNECT_BACKOFF_START_SEC
                if not await asyncio.to_thread(_agent_has_active_tasks, self.cn):
                    break
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_BACKOFF_MAX_SEC)
        finally:
            # Same skip as above: a task that ends right after a busy
            # refusal must not flip the status that refusal just proved
            # alive — from here the liveness probe owns the status.
            if not self._busy_refused:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(_mark_offline, self.cn)

    async def _run_once(self) -> bool:
        """One dial + session. Returns True when the session ended CLEANLY
        (hello handshake completed, transport closed without a protocol
        error — the reconnect backoff resets); False after a failed
        handshake. Raises for dial errors (caller backoffs),
        _SessionFailed on protocol errors / pong timeout (no backoff
        reset) and _ConnectionEnded to stop the task."""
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
                ssl=_tls_context(),
                limit=frame_codec.MAX_FRAME_BYTES + 1024,
            ),
            timeout=CONNECT_TIMEOUT_SEC,
        )
        try:
            self._writer = writer
            if not await _verify_peer_identity(writer, self.cn):
                return False
            if not await self._handle_hello(reader, writer):
                return False
            # Fresh-connection dispatch: pending offers first, then stops
            # (never re-offers of running missions — module docstring).
            # The dispatch holds the per-connection offer lock so a
            # concurrent direct dispatch (send_pending_offers) can never
            # claim the same pending task twice.
            async with self._offer_dispatch_lock:
                dispatch = await asyncio.to_thread(_pending_offers, self.cn)
                sent = 0
                try:
                    for _mission_id, envelope in dispatch:
                        await self._send_json(writer, frame_codec.MISSION, envelope)
                        sent += 1
                except Exception:
                    # The connection dropped mid-dispatch: revert every offer
                    # that was NOT sent back to "pending" so the reconnect
                    # loop re-offers it — a send failure must never strand a
                    # task in "starting" (nothing else ever retries it).
                    unsent = [mission_id for mission_id, _env in dispatch[sent:]]
                    log.warning(
                        "offer dispatch to agent %s failed after %d/%d frame(s); "
                        "reverting unsent offers to pending",
                        self.cn,
                        sent,
                        len(dispatch),
                    )
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(_revert_unsent_offers, self.cn, unsent)
                    raise
            # Direct sends may proceed from here on: the handshake is done
            # and this dispatch already claimed every pending offer, so a
            # direct send can no longer race it (see _session_live).
            self._session_live = True
            for mission_id in await asyncio.to_thread(_pending_stops, self.cn):
                await self.send_mission_stop(mission_id)
            await self._session_loop(reader, writer)
            return True
        finally:
            self._session_live = False
            self._writer = None
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_hello(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        """The agent's first frame MUST be hello with protocol == 1
        (PROTOCOL.md section 2); anything else gets an error frame (when
        possible) and a close. An ERROR frame as the first frame is the
        agent REFUSING the dial (it sends one before any hello when the
        connection is not accepted): a BUSY-type refusal (code=busy) is
        logged and answered with a close only — the agent stays trusted
        online (issue #22)."""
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
            if frame_type == frame_codec.ERROR:
                # An error frame as the FIRST frame is a dial refusal (the
                # agent sends it before any hello). The BUSY-type refusal
                # (code=busy — the agent's single NV connection slot is
                # taken, PROTOCOL.md section 2) proves the agent alive:
                # log it and leave the status alone (issue #22) — run()
                # skips the offline mark and the backoff retry re-offers
                # once the slot frees up. No error frame back: the agent
                # is already closing this connection.
                refusal = _busy_refusal(payload)
                if refusal is not None:
                    self._busy_refused = True
                    log.warning(
                        "agent %s refused the dial: busy (detail=%s); agent "
                        "stays online, retrying after backoff",
                        self.cn,
                        refusal.get("detail"),
                    )
                    return False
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
        violation = _hello_violation(message, self.cn)
        if violation == "protocol":
            protocol = message.get("protocol") if isinstance(message, dict) else None
            log.warning("agent %s hello has unsupported protocol %r", self.cn, protocol)
            await self._send_error(writer, "protocol_version", "protocol 1 required")
            return False
        if violation == "agent_id":
            # Identity spoofing guard (PROTOCOL.md section 2: the agent
            # cert CN = host identity): hello.agent_id must equal the
            # peer cert CN already verified in _verify_peer_identity.
            # Checked BEFORE the hello is trusted (no mark_online /
            # capability sheet refresh from a spoofed identity).
            log.warning(
                "agent %s hello agent_id %r does not match the peer cert CN; closing",
                self.cn,
                message.get("agent_id"),
            )
            await self._send_error(writer, "bad_request", "agent_id mismatch")
            return False
        capabilities = message.get("capabilities")
        hostname = message.get("hostname")
        await asyncio.to_thread(
            _hello_online,
            self.cn,
            capabilities if isinstance(capabilities, dict) else None,
            hostname if isinstance(hostname, str) else None,
        )
        return True

    async def _session_loop(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Main loop: read frames, ping on a FIXED interval cadence, flush
        the in-memory last-seen to the DB at most every 30 s.

        Ping cadence (PROTOCOL.md section 2: NV MUST ping at least every
        heartbeat_interval_seconds while missions run): the ping timer is
        INDEPENDENT of inbound traffic — agent frames do not postpone it
        (the agent refreshes its watchdog only on frames RECEIVED FROM
        NV, agent/conn.go, so silence-triggered pinging would orphan a
        healthy streaming mission).

        Dead-connection detection stays separate from the cadence: every
        ping must be answered by a pong (same seq) within
        PONG_TIMEOUT_SEC, and any other received frame proves the pipe
        alive (it clears outstanding pings). A ping left unanswered past
        its deadline raises _SessionFailed so the reconnect loop takes
        over; a transport EOF/reset after a working session returns
        cleanly (the backoff resets)."""
        heartbeat = max(1, settings.capture_heartbeat_interval_sec)
        next_ping = time.monotonic() + heartbeat
        last_flush = time.monotonic()
        # A heartbeat can fall between reading the header and the body.
        # Keep that read pending across ticks so the next read starts at a
        # frame boundary.
        frame_read = asyncio.create_task(frame_codec.read_frame(reader))
        try:
            while True:
                now = time.monotonic()
                timeout = max(0.0, next_ping - now)
                if self._pings_outstanding:
                    pong_deadline = min(self._pings_outstanding.values())
                    timeout = min(timeout, max(0.0, pong_deadline - now))
                frame_ready = False
                if timeout > 0:
                    done, _ = await asyncio.wait((frame_read,), timeout=timeout)
                    frame_ready = bool(done)
                if not frame_ready:
                    now = time.monotonic()
                    if self._pings_outstanding and now >= min(
                        self._pings_outstanding.values()
                    ):
                        raise _SessionFailed(
                            f"no pong within {PONG_TIMEOUT_SEC}s (dead connection)"
                        )
                    # Send the fixed-interval ping even when frames are ready.
                    self._ping_seq += 1
                    self._pings_outstanding[self._ping_seq] = now + PONG_TIMEOUT_SEC
                    await self._send_json(
                        writer,
                        frame_codec.PING,
                        {
                            "type": "ping",
                            "seq": self._ping_seq,
                            "ts": mission_protocol.rfc3339_utc(datetime.now(UTC)),
                        },
                    )
                    next_ping = time.monotonic() + heartbeat
                    continue
                try:
                    frame_type, payload = frame_read.result()
                except ConnectionError:
                    # A transport EOF/reset ends a working session cleanly.
                    return
                self._last_seen = datetime.now(UTC)
                if frame_type != frame_codec.PONG:
                    # Any non-pong frame proves the pipe alive: pings that
                    # were in flight count as answered-by-implication.
                    self._pings_outstanding.clear()
                if time.monotonic() - last_flush >= LAST_SEEN_FLUSH_SEC:
                    last_flush = time.monotonic()
                    await asyncio.to_thread(_refresh_last_seen, self.cn)
                await self._handle_frame(writer, frame_type, payload)
                frame_read = asyncio.create_task(frame_codec.read_frame(reader))
        finally:
            frame_read.cancel()
            await asyncio.gather(frame_read, return_exceptions=True)

    async def _handle_frame(
        self, writer: asyncio.StreamWriter, frame_type: int, payload: bytes
    ) -> None:
        """One agent frame. Returns when the connection stays up; raises
        _SessionFailed when the session must end on a protocol error (the
        reconnect backoff must NOT reset — module docstring)."""
        if frame_type == frame_codec.CHUNK:
            # Slice 3 (milestone A): persist-then-ack (PROTOCOL.md §4,
            # decision #16). A chunk is NEVER a protocol violation: bad
            # payloads and unknown missions are logged + audited and left
            # unacked — the agent retries then parks them (§4), and a
            # reconnect re-delivers the parked bytes.
            self._chunks_seen += 1
            await self._handle_chunk_frame(writer, payload)
            return
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            log.warning(
                "agent %s sent malformed JSON (frame type 0x%02x); closing",
                self.cn,
                frame_type,
            )
            raise _SessionFailed(
                f"malformed JSON in frame type 0x{frame_type:02x}"
            ) from None
        if not isinstance(message, dict):
            log.warning("agent %s sent non-object JSON; closing", self.cn)
            raise _SessionFailed("non-object JSON payload") from None

        if frame_type == frame_codec.PONG:
            seq = message.get("seq")
            if (
                isinstance(seq, int)
                and not isinstance(seq, bool)
                and seq in self._pings_outstanding
            ):
                self._pings_outstanding.pop(seq, None)
            else:
                # Unsolicited / stale pong (PROTOCOL.md section 2: pong
                # carries the same seq as its ping): counted and logged,
                # never silently accepted — but a stale pong alone does
                # not desync anything (pings re-fire on cadence), so the
                # connection stays up. A burst of these points at a
                # broken agent.
                self._pong_mismatches += 1
                log.warning(
                    "agent %s sent pong seq %r with no matching outstanding ping "
                    "(mismatch #%d)",
                    self.cn,
                    seq,
                    self._pong_mismatches,
                )
            return
        if frame_type == frame_codec.MISSION_ACCEPT:
            await asyncio.to_thread(
                _handle_mission_accept, self.cn, message.get("mission_id")
            )
            return
        if frame_type == frame_codec.MISSION_REFUSE:
            await asyncio.to_thread(
                _handle_mission_refuse,
                self.cn,
                message.get("mission_id"),
                message.get("code"),
                message.get("detail"),
            )
            return
        if frame_type == frame_codec.MISSION_STATUS:
            await asyncio.to_thread(
                _handle_mission_status,
                self.cn,
                message.get("mission_id"),
                message,
            )
            return
        if frame_type == frame_codec.MISSION_COMPLETE:
            await asyncio.to_thread(
                _handle_mission_complete, self.cn, message.get("mission_id"), message
            )
            return
        if frame_type == frame_codec.ERROR:
            log.error(
                "agent %s sent error frame: code=%s detail=%s",
                self.cn,
                message.get("code"),
                message.get("detail"),
            )
            raise _SessionFailed(
                f"agent error frame: code={message.get('code')!r} "
                f"detail={message.get('detail')!r}"
            ) from None

        # Unknown frame types are fatal (PROTOCOL.md section 1): error
        # frame best-effort, then close.
        log.warning(
            "agent %s sent unknown frame type 0x%02x; closing", self.cn, frame_type
        )
        await self._send_error(writer, "bad_request", "unknown frame type")
        raise _SessionFailed(f"unknown frame type 0x{frame_type:02x}") from None

    async def _handle_chunk_frame(
        self, writer: asyncio.StreamWriter, payload: bytes
    ) -> None:
        """One CHUNK frame (PROTOCOL.md §4): parse, persist durably on a
        worker thread, THEN ack. The session loop awaits this, so acks go
        out strictly after their bytes are durable — the agent frees the
        chunk on ack (decision #16) and an ack-before-durable would lose
        capture data on the retry boundary.

        No-ack paths keep the connection up (the agent's own recovery):
        - malformed payload: audit + log (chunk_ingest.record_malformed_chunk);
        - unknown mission: audit + log inside ingest_chunk (e.g. after an
          NV DB loss — parked chunks get re-delivered on reconnect);
        - storage failure (disk/DB): logged, NOT acked — the agent retries
          the identical bytes later.

        Chunks arriving after a stop was requested are still stored+acked:
        §3 graceful stop has the agent flush the partial chunk and deliver
        buffered chunks best-effort AFTER the stop, so mission state is
        deliberately not checked here — only mission existence is.
        """
        try:
            chunk = chunk_ingest.parse_chunk_payload(payload)
        except chunk_ingest.ChunkPayloadError as exc:
            await asyncio.to_thread(
                chunk_ingest.record_malformed_chunk, self.cn, len(payload), str(exc)
            )
            return
        try:
            result = await asyncio.to_thread(
                chunk_ingest.ingest_chunk,
                self.cn,
                chunk.mission_id,
                chunk.seq,
                chunk.gzip_data,
            )
        except Exception:
            # Never ack unproven durability; the reconnect loop must NOT
            # treat a storage hiccup as a session failure either, so the
            # exception is fully absorbed here.
            log.exception(
                "chunk ingest failed (agent %s, mission %s, seq %d); not acked",
                self.cn,
                chunk.mission_id,
                chunk.seq,
            )
            return
        if result.outcome == "unknown_mission":
            # Already audited inside ingest_chunk.
            return
        # "stored" and "duplicate" both carry durable bytes: the ack is
        # idempotent for duplicates (PROTOCOL.md §4 — re-ack MUST be a
        # no-op), which covers reconnect re-delivery (identical bytes for
        # a given (mission_id, seq), §4) and lost-ack redelivery.
        await self._send_json(
            writer,
            frame_codec.CHUNK_ACK,
            {"type": "chunk_ack", "mission_id": chunk.mission_id, "seq": chunk.seq},
        )
        # Slice 3 milestone B: the durable bytes now need folding into the
        # mission's merged live topology (strict seq order per agent,
        # coalesced on a background worker — never on this session loop,
        # never blocking the ack above). Scheduled for duplicates too: a
        # duplicate implies an earlier store whose schedule could have
        # been lost (e.g. a crash between store and schedule), and the
        # scan is a cheap no-op when nothing is applicable.
        mission_live.schedule_apply(chunk.mission_id)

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
        session is not fully established — the fresh-connection dispatch
        re-sends "stopping" tasks right after hello, and the reconnect
        path keeps re-sending them)."""
        if self._writer is None or not self._session_live:
            return
        await self._send_json(
            self._writer,
            frame_codec.MISSION_STOP,
            {"type": "mission_stop", "mission_id": mission_id},
        )

    def session_ready(self) -> bool:
        """True when this connection can carry a direct NV->agent frame
        right now: the handshake is complete AND the fresh-connection
        dispatch has finished (the _session_live window). The release
        plan consults this BEFORE deciding a host is armed — armed =
        accepted AND connection live at release time (issue #16)."""
        return self._writer is not None and self._session_live

    async def send_mission_release(self, mission_id: str) -> None:
        """Send one mission_release on the live connection (two-phase
        start, PROTOCOL.md §3b): the agent opens its packet sources on
        receipt and answers with its first mission_status frame.

        Unlike send_mission_stop this RAISES when the session is not
        fully established — a release has NO retry path (the arm phase is
        one-shot; re-releasing after a lost send would start captures on
        an unknown schedule), so the caller logs the failure and the
        agent's own release-timeout abort is the documented safety net
        (the prepared mission is aborted cleanly, buffer still empty)."""
        if self._writer is None or not self._session_live:
            raise RuntimeError(f"no fully established session for agent {self.cn}")
        await self._send_json(
            self._writer,
            frame_codec.MISSION_RELEASE,
            mission_protocol.build_mission_release(mission_id),
        )

    async def send_pending_offers(self) -> None:
        """Dispatch this agent's pending offers DIRECTLY on the live
        connection — the mirror of the fresh-connection dispatch in
        _run_once, with the same semantics:

        - _pending_offers builds + commits every envelope first (each task
          flips to "starting" with its audit row BEFORE the frame is sent);
        - the envelopes go out in order;
        - a send failure reverts the tasks whose frame never made it onto
          the wire back to "pending" (_revert_unsent_offers) so a dying
          connection can never strand a task in "starting" — the reconnect
          loop re-offers them.

        Single-writer discipline: like send_mission_stop, this runs on the
        dialer loop thread (scheduled by DialerThread.deliver_offers) and
        reads the writer exactly once, so it never races _session_loop's
        writer bookkeeping. The offer lock serializes the dispatch against
        the fresh-connection dispatch (one claim per pending task).

        No-op when the session is not fully established (_writer is None
        or the handshake/dispatch has not completed): the running
        connection task re-dispatches after its next hello — exactly the
        mission_stop fallback.

        Interleaving note: on a FRESH connection the wire order is
        strictly offers-then-stops (_run_once). On a LIVE connection a
        direct offer may interleave with a direct mission_stop for another
        mission (both single frames on the same loop thread; each frame is
        written atomically). That is accepted: the offers-before-stops
        ordering matters only for a fresh connection where the agent has
        seen neither mission yet — on an established session every frame
        is independently actionable by the agent.
        """
        async with self._offer_dispatch_lock:
            writer = self._writer
            if writer is None or not self._session_live:
                return
            dispatch = await asyncio.to_thread(_pending_offers, self.cn)
            sent = 0
            try:
                for _mission_id, envelope in dispatch:
                    # Issue #30: bound the send (writer.write + drain) with
                    # the same NOTIFY_TIMEOUT_SEC the notify path uses. A
                    # stalled/dead peer whose TCP window is full would
                    # otherwise hang this coroutine — and with it the probe
                    # sweep's gather, which awaits this dispatch for
                    # stranded offers — unbounded. A TimeoutError lands in
                    # the revert branch below like any other send failure.
                    await asyncio.wait_for(
                        self._send_json(writer, frame_codec.MISSION, envelope),
                        timeout=NOTIFY_TIMEOUT_SEC,
                    )
                    sent += 1
            except Exception:
                # The connection dropped mid-dispatch: revert every offer
                # that was NOT sent back to "pending" so the reconnect
                # loop re-offers it — a send failure must never strand a
                # task in "starting" (nothing else ever retries it).
                unsent = [mission_id for mission_id, _env in dispatch[sent:]]
                log.warning(
                    "direct offer dispatch to agent %s failed after %d/%d "
                    "frame(s); reverting unsent offers to pending",
                    self.cn,
                    sent,
                    len(dispatch),
                )
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(_revert_unsent_offers, self.cn, unsent)
                raise


# ── Agent liveness probe (periodic sweep on the dialer loop) ───────────


async def _probe_agent_liveness(cn: str, host: str, port: int) -> dict:
    """One TLS liveness probe against an agent endpoint (module
    docstring). The probe is NOT an AgentConnection: it opens ONE mTLS
    connection (same CA trust + NV client cert and the same connect
    timeout as a real dial), verifies the peer cert CN, reads the
    agent's first frame within HELLO_TIMEOUT_SEC and applies the same
    hello rules via _hello_violation — then CLOSES. It never dispatches
    offers, claims pending tasks, sends pings or enters the reconnect
    loop (the agent-side watchdog is mission-scoped, so a hello-only
    connection that immediately closes carries nothing).

    Returns the validated hello message (capabilities included) when the
    agent is alive; None on ANY failure (connect timeout/refusal, TLS
    error, no/invalid hello, CN mismatch) — the caller owns the status
    bookkeeping (including the live-connection race guard).
    """
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=_tls_context()),
            timeout=CONNECT_TIMEOUT_SEC,
        )
    except Exception as exc:
        log.info(
            "liveness probe for agent %s: connect failed (%s: %s)",
            cn,
            type(exc).__name__,
            exc,
        )
        return None
    try:
        if not await _verify_peer_identity(writer, cn):
            return None
        try:
            frame_type, payload = await asyncio.wait_for(
                frame_codec.read_frame(reader), timeout=HELLO_TIMEOUT_SEC
            )
        except (TimeoutError, OSError, frame_codec.FrameError) as exc:
            log.info(
                "liveness probe for agent %s: no usable first frame (%s: %s)",
                cn,
                type(exc).__name__,
                exc,
            )
            return None
        if frame_type != frame_codec.HELLO:
            log.info(
                "liveness probe for agent %s: frame type 0x%02x instead of hello",
                cn,
                frame_type,
            )
            return None
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            log.info("liveness probe for agent %s: malformed hello", cn)
            return None
        violation = _hello_violation(message, cn)
        if violation is not None:
            log.info(
                "liveness probe for agent %s: hello rejected (%s)", cn, violation
            )
            return None
        return message
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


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
        # Periodic agent liveness probe task (created in _run on the
        # loop this thread owns; None when the probe is disabled).
        self._probe_task: asyncio.Task | None = None
        self._thread = threading.Thread(
            target=self._run, name="netvisor-dialer", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=10):
            log.error("dialer thread failed to start its event loop")
        # Slice 4: the orphan/retention-of-stuck-missions sweep rides on
        # the dialer's lifecycle (there is nothing to sweep before the
        # first mission, and tests disable it explicitly via env).
        if settings.capture_orphan_sweep_enabled:
            capture_lifecycle.start_orphan_sweeper()

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        # Periodic agent liveness probe (module docstring): idle agents
        # have no connection task, so without this sweep they would show
        # "offline" forever after their last session ended. Spawned here
        # — before run_forever — so the task is owned by THIS loop from
        # the start and cancelled by shutdown() (_cancel_all). An
        # interval <= 0 disables the probe entirely (tests).
        if settings.capture_agent_probe_interval_sec > 0:
            self._probe_task = self._loop.create_task(
                self._agent_probe_loop(), name="agent-liveness-probe"
            )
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

    def deliver_offers(self, cn: str) -> None:
        """Dispatch this agent's pending offers: directly on the live
        connection when one exists, else dial a fresh connection (its
        post-hello dispatch sends pending offers automatically)."""
        if not self._loop_is_running():
            log.error("dialer loop not running; cannot dispatch offers to agent %s", cn)
            return
        future = asyncio.run_coroutine_threadsafe(self._deliver_offers(cn), self._loop)
        try:
            future.result(timeout=NOTIFY_TIMEOUT_SEC)
        except Exception:
            log.exception("offer dispatch to agent %s failed", cn)

    def shutdown(self) -> None:
        """Cancel all connection tasks and stop the loop (tests only)."""
        capture_lifecycle.stop_orphan_sweeper()
        ARM_REGISTRY.clear()  # arm-timeout timers die with the entries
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

    async def _deliver_offers(self, cn: str) -> None:
        entry = self._connections.get(cn)
        if entry is not None and not entry.task.done():
            try:
                await entry.conn.send_pending_offers()
            except Exception:
                log.exception(
                    "direct offer dispatch failed (agent %s); the reconnect "
                    "path will re-send pending offers",
                    cn,
                )
            return
        await self._ensure(cn)

    # -- two-phase synchronized start (issue #16): arm phase + release --

    def register_arm_phase(self, mission_id: str, cns: list[str]) -> None:
        """Open the arm phase for a freshly created mission (called from
        the sync notify path BEFORE the offers are dispatched — an accept
        can only arrive after its offer): the registry entry plus the
        arm-timeout timer on the dialer loop (frozen decision #3: the
        timer is anchored at mission CREATION). Never raises."""
        try:
            entry = ARM_REGISTRY.register(mission_id, cns)
            if entry is None:
                return  # already registered (one notify per create)
            if not self._loop_is_running():
                log.error(
                    "dialer loop not running; no arm timer for mission %s",
                    mission_id,
                )
                ARM_REGISTRY.drop(mission_id)
                return
            future = asyncio.run_coroutine_threadsafe(
                self._arm_timer(mission_id), self._loop
            )
            ARM_REGISTRY.attach_timer(mission_id, future)
        except Exception:
            log.exception("arm-phase registration failed for mission %s", mission_id)

    def schedule_release(self, mission_id: str, cause: str) -> None:
        """Fire-and-forget release trigger (the all-settled path, called
        from a frame-handler worker thread): schedules _execute_release on
        the loop. Never raises, never blocks."""
        if not self._loop_is_running():
            log.error(
                "dialer loop not running; cannot release mission %s", mission_id
            )
            return
        asyncio.run_coroutine_threadsafe(
            self._execute_release(mission_id, cause=cause), self._loop
        )

    async def _arm_timer(self, mission_id: str) -> None:
        """The arm-phase timeout (frozen decisions #3/#4): after
        capture_arm_timeout_sec the partial-arm policy fires — release the
        armed hosts, fail the rest. Sleeps on the loop; cancelled by the
        registry drop (all-settled release, terminal mission, dialer
        reset), and harmless when it wakes on a consumed entry (the claim
        inside _execute_release returns None)."""
        try:
            await asyncio.sleep(max(1, settings.capture_arm_timeout_sec))
        except asyncio.CancelledError:
            return
        await self._execute_release(mission_id, cause="timeout")

    def _release_plan(self, accepted: frozenset[str]) -> tuple[list[str], list[str]]:
        """Split the accepted CNs into (live, not_live) at the release
        moment — loop-thread only, like all _connections access. Documented
        reading (issue #16): armed = accepted AND a fully established
        connection at release time; an accepted host whose connection is
        gone is NOT released and fails with the arm-timeout detail."""
        live: list[str] = []
        not_live: list[str] = []
        for cn in sorted(accepted):
            entry = self._connections.get(cn)
            if (
                entry is not None
                and not entry.task.done()
                and entry.conn.session_ready()
            ):
                live.append(cn)
            else:
                not_live.append(cn)
        return live, not_live

    async def _execute_release(self, mission_id: str, *, cause: str) -> None:
        """The release moment (all-settled or arm timeout). Claims the
        release exactly once in the registry, probes liveness on the loop,
        runs the DB bookkeeping on a worker (fail the not-armed tasks,
        audit), then sends mission_release to each live host in sorted CN
        order (deterministic). Never raises (fire-and-forget callers)."""
        try:
            accepted = ARM_REGISTRY.claim_release(mission_id)
            if accepted is None:
                return  # already released, terminal, or the entry is gone
            live, not_live = self._release_plan(accepted)
            if not_live:
                log.warning(
                    "mission %s release (%s): %d accepted host(s) without a "
                    "live connection at release time: %s",
                    mission_id,
                    cause,
                    len(not_live),
                    ", ".join(not_live),
                )
            arm_timeout = max(1, settings.capture_arm_timeout_sec)
            plan = await asyncio.to_thread(
                _prepare_mission_release,
                mission_id,
                accepted,
                live,
                cause,
                arm_timeout,
            )
            for cn in plan["release"]:
                entry = self._connections.get(cn)
                conn = (
                    entry.conn
                    if entry is not None and not entry.task.done()
                    else None
                )
                if conn is None:
                    log.warning(
                        "mission %s: release for agent %s skipped (connection "
                        "gone between plan and send); the agent's own "
                        "release-timeout abort is the safety net",
                        mission_id,
                        cn,
                    )
                    continue
                try:
                    await conn.send_mission_release(mission_id)
                except Exception:
                    # Release-send-failure semantics (documented, issue
                    # #16): the release is one-shot — no retry, no revert.
                    # The task keeps its state; the agent's own
                    # release-timeout aborts the prepared mission cleanly
                    # (audit mission_release_timeout, empty buffer) and its
                    # terminal frames free NV's task slot; if the agent is
                    # gone for good, the orphan sweep reaps the task.
                    log.exception(
                        "mission %s: release send to agent %s failed",
                        mission_id,
                        cn,
                    )
            # The release decision is made — the arm entry must never be
            # RE-OPENED for this mission (one arm phase per mission
            # lifetime, issue #16 spec review): keep it as a TOMBSTONE so
            # _ensure_arm_phase's registry check keeps blocking, unless
            # the mission went terminal during the bookkeeping (e.g. the
            # zero-armed failure) — a terminal mission is never
            # dispatchable again, so its entry can go entirely.
            if plan["terminal"]:
                ARM_REGISTRY.drop(mission_id)
            else:
                ARM_REGISTRY.tombstone(mission_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("mission release for %s failed", mission_id)

    # -- agent liveness probe (runs on this loop) --

    async def _agent_probe_loop(self) -> None:
        """Periodic agent liveness sweep (module docstring). Sleeps FIRST
        (a fresh dialer must not probe before anything is registered)
        and re-reads the interval every cycle so a value flipped to
        <= 0 stops the sweep. Never dies: a failing sweep is logged and
        the next tick retries."""
        while True:
            interval = settings.capture_agent_probe_interval_sec
            if interval <= 0:
                return  # disabled
            await asyncio.sleep(interval)
            try:
                await self._agent_probe_sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("agent liveness probe sweep failed")

    async def _agent_probe_sweep(self) -> None:
        """One sweep pass over every registered agent with a listen
        endpoint. Agents the MISSION path owns are not probed (module
        docstring, issue #23):

        - a LIVE connection task: the real connection handler owns the
          agent's status — skipped entirely;
        - a DISPATCHABLE pending offer: the sweep RE-KICKS the mission
          dispatch instead of probing (the same _deliver_offers entry
          point notify_mission_created triggers), so the offer goes out
          over the mission dial and the agent's single NV connection
          slot is never occupied by a probe.

        The re-kick is the recovery path for offers stranded by a
        backend restart (the creation-time notify is long gone and the
        orphan sweep excludes "pending" tasks): without it a healthy
        agent with a stranded offer would never be dialed again. It is
        idempotent and bounded: _deliver_offers schedules through the
        same _connections registry the notify path uses (_ensure reuses
        a live entry, never doubles one), and once that task is live the
        later sweeps see the agent in the live set and skip it until the
        task ends. The dispatch attempt follows the normal reconnect
        semantics — a busy refusal keeps the agent online (#22) and the
        retry loop re-dials with backoff.

        Both predicates are evaluated FRESH on every sweep: an idle
        agent is probed every interval, and once its offer is dispatched
        / its mission connection closes the next sweep resumes probing —
        no permanent suppression. Probes run concurrently, each bounded
        by its own timeouts (connect + hello), so one hung agent never
        stalls the sweep beyond them."""
        endpoints = await asyncio.to_thread(_agent_probe_targets)
        if not endpoints:
            return
        live = self._live_connection_cns()
        pending = await asyncio.to_thread(_agents_with_pending_offers)
        redial = [
            cn for cn, _addr, _port in endpoints if cn in pending and cn not in live
        ]
        await asyncio.gather(
            *(self._deliver_offers(cn) for cn in redial),
            *(
                self._probe_agent(cn, host, port)
                for cn, host, port in endpoints
                if cn not in pending and cn not in live
            ),
            return_exceptions=True,
        )

    async def _probe_agent(self, cn: str, host: str, port: int) -> None:
        """Probe one agent and apply the status bookkeeping: a valid
        hello marks it ONLINE (+ capability sheet refresh — the automatic
        unknown->online transition, issue #15), any probe failure marks
        an agent that has connected at least once OFFLINE via
        _probe_mark_offline — whose DB-level guards (status != "unknown"
        and the last_seen comparison, not this loop-thread check) are
        what keep a not-yet-installed agent "unknown" and guarantee the
        status of a connection that attached mid-probe cannot be
        superseded by a stale offline mark."""
        # Reference time for the offline guard: captured BEFORE the probe
        # connection is opened, so any connection activity committed after
        # this moment (a dispatch dialing mid-probe) has a fresher
        # last_seen and wins over the probe's failed-probe offline mark.
        probe_started_at = datetime.now(UTC)
        hello: dict | None = None
        try:
            hello = await _probe_agent_liveness(cn, host, port)
        except Exception:
            # A probe must never break the sweep: treat as failed.
            log.exception("liveness probe for agent %s crashed", cn)
        if hello is not None:
            capabilities = hello.get("capabilities")
            hostname = hello.get("hostname")
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    _hello_online,
                    cn,
                    capabilities if isinstance(capabilities, dict) else None,
                    hostname if isinstance(hostname, str) else None,
                )
            return
        # Cheap fast path only (skip even attempting the write); the
        # DB-level last_seen guard in _probe_mark_offline is the
        # authoritative check.
        if self._has_live_connection(cn):
            log.info(
                "liveness probe for agent %s failed, but a live connection "
                "appeared while probing; its status bookkeeping wins",
                cn,
            )
            return
        with contextlib.suppress(Exception):
            await asyncio.to_thread(_probe_mark_offline, cn, probe_started_at)

    def _has_live_connection(self, cn: str) -> bool:
        """True when cn currently has a connection task that has not
        finished (loop-thread only, like all _connections access)."""
        entry = self._connections.get(cn)
        return entry is not None and not entry.task.done()

    def _live_connection_cns(self) -> set[str]:
        """CNs with a live connection entry (loop-thread only)."""
        return {
            cn
            for cn, entry in self._connections.items()
            if not entry.task.done()
        }

    async def _cancel_all(self) -> None:
        probe = self._probe_task
        if probe is not None and not probe.done():
            probe.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await probe
        # Arm-phase timers: cancel + give the loop a tick to process the
        # cancellations so no sleeping timer task is still pending when
        # the loop closes (no "Task was destroyed but it is pending").
        for future in ARM_REGISTRY.timer_futures():
            future.cancel()
        await asyncio.sleep(0)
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


def ensure_dialer_started() -> None:
    """Start the dialer thread unless it is already running (idempotent
    thin wrapper around _get_dialer()).

    WHY this must be called at application startup (startup_init): the
    dialer thread owns the periodic agent liveness probe. Without an
    eager start the dialer is created lazily by the mission notify hooks
    only, so on a fresh boot with no missions there is NO dialer and NO
    probe — idle agents would keep their stale "offline" status until
    the first mission was created, defeating the feature.

    Never raises (mirrors the notify hooks' never-raise posture), but a
    startup failure is loud (log.exception = ERROR + traceback); the
    notify hooks retry lazily on the first mission either way.
    """
    try:
        _get_dialer()
    except Exception:
        log.exception("dialer thread failed to start at application startup")


def reset_dialer() -> None:
    """Stop the dialer thread and drop the singleton (tests)."""
    global _DIALER
    with _DIALER_LOCK:
        instance, _DIALER = _DIALER, None
    if instance is not None:
        instance.shutdown()
    # Belt and braces: a registry whose dialer was never constructed (or
    # an instance lost between the two steps) must not leak arm entries.
    ARM_REGISTRY.clear()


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
    """Dispatch the pending offers of this mission's agents (called from
    the sync route context after commit).

    Two-phase start (issue #16): the arm phase is registered BEFORE the
    offers go out (the arm-timeout timer is anchored at mission creation)
    so the accepts that follow can trigger the release.

    For each agent CN: direct dispatch on the live connection when one
    exists (the offer goes out immediately — the frozen user story is
    mission -> live graph assembling without waiting for a reconnect),
    otherwise dial a fresh connection whose post-hello dispatch picks the
    pending offers up. Never raises: a dispatch failure must never fail
    an already-committed request.
    """
    try:
        dialer = _get_dialer()
        cns = _mission_dial_targets(mission_id)
        dialer.register_arm_phase(mission_id, cns)
        for cn in cns:
            dialer.deliver_offers(cn)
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


def notify_mission_stop_task(agent_cn: str, mission_id: str) -> None:
    """Deliver mission_stop to ONE agent — the per-host stop (issue #32):
    the service flipped ONLY the targeted host's task to "stopping", so
    only this agent is dispatched (the whole-mission notify_mission_stop
    above stays unchanged).

    Same delivery posture as notify_mission_stop: direct send on the live
    connection when one exists, otherwise dial a fresh connection — its
    post-hello dispatch re-sends stops for this agent's "stopping" tasks
    (_pending_stops), so the per-host stop survives reconnects with no
    new queueing logic. Never raises.
    """
    try:
        _get_dialer().deliver_stop(agent_cn, mission_id)
    except Exception:
        log.exception(
            "mission %s stop dispatch to agent %s failed", mission_id, agent_cn
        )
