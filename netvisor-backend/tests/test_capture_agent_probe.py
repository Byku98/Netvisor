"""Agent liveness probe tests (periodic sweep on the dialer thread).

AgentConnection.run() only keeps dialing while the agent holds active
tasks, so an IDLE agent has no connection at all and would show
"offline" forever after its last session ended. The probe (dialer
thread, every capture_agent_probe_interval_sec, <= 0 disables) gives
idle agents a truthful online/offline status without ever dispatching
offers, claiming tasks or touching agents that have a live connection
or a dispatchable pending offer (issue #23: the mission dial must
reach those — a probe connection would occupy the agent's single NV
connection slot). For a pending-offer agent without a live connection
the sweep itself re-kicks the mission dispatch — the recovery path for
offers stranded by a backend restart. Agents still in status "unknown"
(never connected) are probed too (issue #15): a valid hello flips them
online — the automatic unknown->online transition — while a failed
probe leaves the not-yet-installed status untouched (the offline write
carries a status guard).

Reuses the TLS loopback harness from the dialer suite (FakeAgent). The
probe is disabled suite-wide via env in conftest.py (mirroring the
orphan sweeper) and enabled per-test by monkeypatching
settings.capture_agent_probe_interval_sec BEFORE the fresh dialer
thread is created (the interval is read when the dialer starts).
"""

import asyncio
import socket
from datetime import UTC, datetime, timedelta

import pytest

# Reuse the TLS loopback harness from the dialer suite (the same harness
# the real agent traffic runs through; the dialer_env fixture lives in
# tests/conftest.py).
from test_capture_dialer import (
    FakeAgent,
    _agent_row,
    _auth_cookie,
    _latest_task,
    _make_dial_agent,
    _mission_body,
    _unique_cn,
    wait_task_state,
    wait_until,
)

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureAgent
from src.services import agent_registry
from src.services import dialer as dialer_module


@pytest.fixture(autouse=True)
def _prune_stale_agents():
    """The shared per-worker test DB keeps every agent row earlier suites
    created; a probe sweep passes over ALL of them (each a dead endpoint
    that costs a connect timeout). Prune them before every probe test so
    one sweep pass only sees the test's own agents — this keeps both the
    background loop's passes and the tests' DIRECT sweep invocations
    cheap (a full sweep over a polluted registry can exceed the
    run_coroutine_threadsafe result timeouts)."""
    with SessionLocal() as session:
        session.query(CaptureAgent).delete()
        session.commit()
    yield


def _closed_port() -> int:
    """A 127.0.0.1 port that REFUSES connections: bound once to obtain a
    free number, then released (nothing listens on it afterwards)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _register_online(cn: str, port: int) -> None:
    """Registry row for an endpoint, first marked ONLINE — so a later
    "offline" status can only come from the probe itself (its own
    short-lived session; independent of the caller's)."""
    with SessionLocal() as session:
        agent_registry.upsert_agent(session, cn, listen_addr="127.0.0.1", listen_port=port)
        agent_registry.mark_online(session, cn)
        session.commit()


def _run_sweep(dialer) -> None:
    """Run one probe sweep to completion on the dialer loop.

    The direct-invocation determinism pattern (the same style the orphan
    sweep tests use): instead of waiting wall-clock intervals for the
    background loop, a test invokes the exact coroutine the loop calls.
    Every sweep pass evaluates the skip predicates fresh, so one explicit
    pass is the strongest possible evidence about what a pass does."""
    asyncio.run_coroutine_threadsafe(
        dialer._agent_probe_sweep(), dialer._loop
    ).result(timeout=10)


class TestProbeStatus:
    def test_healthy_idle_agent_marked_online(self, dialer_env, db, monkeypatch):
        """An idle agent that ALREADY connected once (its last session
        ended -> the dialer marked it offline and holds no connection for
        it) is brought back ONLINE by the probe — the bug scenario: such
        an agent used to stay "offline" until the next mission."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        cn = _unique_cn()
        with FakeAgent(cn, hostname="probe-host.lab") as agent:
            _make_dial_agent(db, cn, agent.port)
            with SessionLocal() as session:
                agent_registry.mark_offline(session, cn)
                session.commit()
            assert _agent_row(cn).status == "offline"
            dialer = dialer_module._get_dialer()
            assert dialer._probe_task is not None, "probe task never started"
            wait_until(
                lambda: _agent_row(cn).status == "online",
                timeout=15,
                message="probe never marked the idle agent online",
            )
            # The hello also refreshed the capability sheet (idle agents
            # get a fresh sheet every sweep) and last_seen.
            sheet = _agent_row(cn).capabilities
            assert sheet["agent_id"] == cn
            assert sheet["interfaces"][0]["name"] == "eth0"
            assert _agent_row(cn).last_seen_at is not None
            # The probe hello path stores the hostname too (issue #39).
            assert _agent_row(cn).display_hostname == "probe-host.lab"
            # The probe sent NOTHING (no offer, no ping): a hello-only
            # connection that immediately closes.
            assert agent.received == []

    def test_bad_hello_leaves_agent_offline(self, dialer_env, db, monkeypatch):
        """The probe applies the SAME hello rules as the connection
        handler (shared _hello_violation): a hello with protocol != 1 is
        a failed probe -> offline, and the bogus hello is never trusted
        (no capability sheet)."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        cn = _unique_cn()
        with FakeAgent(cn, protocol=2) as agent:
            _make_dial_agent(db, cn, agent.port)
            _register_online(cn, agent.port)
            assert _agent_row(cn).status == "online"
            dialer_module._get_dialer()
            wait_until(
                lambda: _agent_row(cn).status == "offline",
                timeout=15,
                message="probe never marked the bad-hello agent offline",
            )
            assert _agent_row(cn).capabilities is None
            assert agent.received == []

    def test_unreachable_agent_marked_offline(self, dialer_env, monkeypatch):
        """A previously ONLINE agent whose endpoint refuses connections
        flips to OFFLINE on the first failed probe (idle agents would
        otherwise stay online/offline forever with no evidence)."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        cn = _unique_cn()
        _register_online(cn, _closed_port())
        assert _agent_row(cn).status == "online"
        dialer_module._get_dialer()
        wait_until(
            lambda: _agent_row(cn).status == "offline",
            timeout=15,
            message="probe never marked the unreachable agent offline",
        )


class TestProbeOfflineGuard:
    """Unit-level tests of _probe_mark_offline's DB-level guard (the
    authoritative race protection; driving the full async interleaving
    would be timing-flaky)."""

    def test_offline_write_skipped_when_connection_marked_online_fresher(
        self, db
    ):
        """The superseded interleaving: the probe captured its start
        timestamp, THEN a real connection attached and committed its
        mark_online (fresher last_seen) — the probe's offline write must
        be SKIPPED so the dispatch's online mark wins."""
        cn = _unique_cn()
        with SessionLocal() as session:
            agent_registry.upsert_agent(
                session, cn, listen_addr="127.0.0.1", listen_port=443
            )
            session.commit()
        # The probe started 1 s before the connection attached (a real
        # probe connection takes ~100 ms; the margin also keeps the test
        # immune to coarse Windows clock ticks).
        probe_started_at = datetime.now(UTC) - timedelta(seconds=1)
        with SessionLocal() as session:
            agent_registry.mark_online(session, cn)  # last_seen = now
            session.commit()
        assert _agent_row(cn).status == "online"

        wrote = dialer_module._probe_mark_offline(cn, probe_started_at)

        assert wrote is False  # offline write skipped
        row = _agent_row(cn)
        assert row.status == "online"  # the dispatch's mark_online won
        assert row.last_seen_at is not None

    def test_offline_write_applies_when_last_seen_stale_or_null(self, db):
        """Normal failed-probe path (complementary guard cases): an
        agent whose last contact PREDATES the probe start (last_seen <=
        probe_started_at) or that has never been seen (NULL) gets the
        offline mark; last_seen itself is never clobbered."""
        stale_cn = _unique_cn()
        _register_online(stale_cn, 443)  # last contact = now
        # The probe started AFTER the agent's last contact: no live
        # connection activity since -> the offline mark applies.
        stale_probe_started = datetime.now(UTC)
        assert dialer_module._probe_mark_offline(
            stale_cn, stale_probe_started
        ) is True
        stale_row = _agent_row(stale_cn)
        assert stale_row.status == "offline"
        assert stale_row.last_seen_at is not None  # kept, not clobbered

        # NULL last_seen but NOT status "unknown" (the agent was marked
        # offline without ever having been seen — issue #15's status
        # guard does not apply to it): the last_seen guard's NULL branch
        # applies the offline mark. A status-"unknown" row (what plain
        # upsert_agent creates) is skipped by the status guard instead —
        # pinned by test_offline_write_skipped_for_unknown_status_agent.
        null_cn = _unique_cn()
        with SessionLocal() as session:
            agent_registry.upsert_agent(
                session, null_cn, listen_addr="127.0.0.1", listen_port=443
            )
            agent_registry.mark_offline(session, null_cn)
            session.commit()
        assert _agent_row(null_cn).last_seen_at is None
        assert dialer_module._probe_mark_offline(
            null_cn, datetime.now(UTC)
        ) is True
        assert _agent_row(null_cn).status == "offline"

    def test_offline_write_skipped_for_unknown_status_agent(self, db):
        """Issue #15: the guard is also STATUS-based — a failed probe
        must not flip a not-yet-installed agent (status "unknown", never
        connected) to "offline". The NULL-last_seen branch of the
        last_seen guard would otherwise match an unknown agent (it has
        never been seen), so this pins that the status condition wins:
        no write, the row keeps "unknown" and last_seen stays unset."""
        cn = _unique_cn()
        with SessionLocal() as session:
            agent_registry.upsert_agent(
                session, cn, listen_addr="127.0.0.1", listen_port=443
            )
            session.commit()
        assert _agent_row(cn).status == "unknown"
        assert _agent_row(cn).last_seen_at is None

        wrote = dialer_module._probe_mark_offline(cn, datetime.now(UTC))

        assert wrote is False  # offline write skipped (status guard)
        row = _agent_row(cn)
        assert row.status == "unknown"  # not-yet-installed distinction kept
        assert row.last_seen_at is None  # untouched

    def test_offline_write_missing_row_is_noop(self, db):
        """A deleted agent row: no-op, False, never raises (mirrors
        _mark_offline's best-effort contract)."""
        assert dialer_module._probe_mark_offline(
            "no-such-agent-cn", datetime.now(UTC)
        ) is False


class TestStartupWiring:
    def test_startup_init_starts_the_dialer(self, monkeypatch):
        """startup_init() must start the dialer thread (the liveness
        probe rides on it): a lazy first creation — the mission notify
        hooks — would defer the first liveness sweep until the first
        mission, so a fresh boot with no missions would leave idle
        agents at their stale status forever."""
        started: list[bool] = []
        monkeypatch.setattr(
            dialer_module, "ensure_dialer_started", lambda: started.append(True)
        )
        from src.api import main as main_module

        main_module.startup_init()
        assert started == [True]


class TestProbeBoundaries:
    def test_probe_skips_agents_with_live_connection(
        self, dialer_env, db, monkeypatch
    ):
        """An agent whose connection task is LIVE is owned by the real
        connection handler: the sweep skips it entirely — no probe
        connection is ever dialed to its endpoint."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        cn = _unique_cn()
        with FakeAgent(cn) as agent:
            _make_dial_agent(db, cn, agent.port)
            dialer = dialer_module._get_dialer()
            dialer.ensure_agent_connection(cn)  # the one real connection
            # The registry row was PRE-marked online by _make_dial_agent,
            # so the status alone proves nothing here: wait for the dial
            # to actually reach the agent before judging the sweeps.
            wait_until(
                lambda: len(agent.connection_starts) >= 1,
                timeout=15,
                message="the real connection never dialed the agent",
            )
            # Drive several sweeps DIRECTLY (no interval wait): every
            # pass must skip the live-connection agent — a probe would
            # have dialed a second connection on its endpoint.
            _run_sweep(dialer)
            _run_sweep(dialer)
            # The live connection is still the ONLY connection the agent
            # ever saw, and the probe loop is still running.
            assert len(agent.connection_starts) == 1
            assert dialer._has_live_connection(cn)
            assert dialer._probe_task is not None and not dialer._probe_task.done()
            assert _agent_row(cn).status == "online"

    def test_pending_offer_suppresses_probe_only_until_dispatched(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """Issue #23: an agent holding a dispatchable pending offer is NOT
        probed — the mission dial must reach it, and a probe connection
        would occupy the agent's single NV connection slot (the mission
        dial would eat a busy refusal plus a reconnect backoff). The
        sweep enforces that by RE-KICKING the mission dispatch for the
        agent, so the one connection it opens is the mission dial that
        delivers the offer — never a probe. An IDLE agent in the SAME
        sweep is still probed (both sweep paths demonstrably ran). Once
        the offer is dispatched and accepted and the mission ends with
        the connection closed, the NEXT sweep probes the agent again —
        the skip predicate is evaluated fresh every sweep, never
        sticky."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        idle_cn = _unique_cn("agent-idle")
        # Phase 1: create the mission while the endpoint is UNREACHABLE —
        # the dispatch fails, the offer stays pending, and the failed dial
        # marks the agent offline (its status is the mission path's to
        # own from here on).
        _make_dial_agent(db, cn, _closed_port())
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        assert _latest_task(cn).state == "pending"
        wait_until(
            lambda: _agent_row(cn).status == "offline",
            timeout=10,
            message="the failed dispatch never marked the agent offline",
        )
        # A fresh dialer starts with NO connection entry for the agent
        # (the post-restart state: pending offer, no live connection) —
        # nothing will dial it except the sweep's re-kick.
        dialer_module.reset_dialer()
        with FakeAgent(cn, auto_complete=True, poison="error") as agent, FakeAgent(
            idle_cn
        ) as idle_agent:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent.port
                )
                session.commit()
            _make_dial_agent(db, idle_cn, idle_agent.port)
            with SessionLocal() as session:
                agent_registry.mark_online(session, idle_cn)
                session.commit()
            dialer = dialer_module._get_dialer()
            # The sweep re-kicks the mission dispatch for the stranded
            # offer — the test triggers no dial of its own. The idle
            # control agent is probed by the same sweep (the probe path
            # ran too, for an agent with nothing pending).
            wait_until(
                lambda: len(idle_agent.connection_starts) >= 1,
                timeout=15,
                message="the idle control agent was never probed (sweep did not run?)",
            )
            wait_until(
                lambda: any(m.get("type") == "mission" for m in agent.received),
                timeout=15,
                message="the sweep never re-kicked the stranded offer's dispatch",
            )
            # Exactly ONE connection on the pending-offer agent's
            # endpoint: the mission dial that delivered the offer. Drive
            # another sweep DIRECTLY: with the offer dispatched and the
            # connection live, the sweep must skip the agent (a probe
            # would have been an additional or frameless connection —
            # the agent's slot was used by the mission, not by a probe).
            _run_sweep(dialer)
            assert len(agent.connection_starts) == 1
            assert len([m for m in agent.received if m.get("type") == "mission"]) == 1

            # Phase 2: the auto-completing agent accepts and completes ->
            # the task goes terminal. The FakeAgent keeps the TLS
            # connection open, so NV's first ping is answered with the
            # poison error frame -> the session fails, run() finds no
            # active tasks and the connection task ends (the registry
            # entry is dropped).
            wait_task_state(cn, "completed")
            wait_until(
                lambda: not dialer._has_live_connection(cn),
                timeout=15,
                message="connection task never ended after mission completion",
            )

            # Phase 3: the next sweep probes the agent again — no
            # permanent suppression. Nothing else dials an agent with no
            # active tasks, so any further connection on its endpoint IS
            # the liveness probe.
            starts_after_mission = len(agent.connection_starts)
            wait_until(
                lambda: len(agent.connection_starts) > starts_after_mission,
                timeout=15,
                message="probe never resumed after the pending offer cleared",
            )
            wait_until(
                lambda: _agent_row(cn).status == "online",
                timeout=10,
                message="the resumed probe never marked the agent online",
            )
            # The probe still sent nothing (hello-only connection): the
            # only mission frame the agent ever received is the one
            # dispatched offer from the sweep's re-kick.
            assert _latest_task(cn).state == "completed"
            offers = [m for m in agent.received if m.get("type") == "mission"]
            assert len(offers) == 1

    def test_sweep_redials_stranded_pending_offer(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """Post-restart recovery (issue #23): notify_mission_created fired
        only at mission creation, the orphan sweep excludes "pending"
        tasks, and the probe skips pending-offer agents — so a backend
        restart with a stranded pending offer would leave the agent
        undialed forever with a stale status. The sweep is the recovery
        path: for a pending-offer agent with NO live connection it
        re-kicks the mission dispatch (the same _deliver_offers entry
        point the creation-time notify uses) instead of probing. One
        sweep pass dials the agent, the offer goes out over the MISSION
        connection, and the agent's status becomes truthful again."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        # Phase 1: the mission is created while the endpoint is
        # unreachable -> the dispatch fails, the offer stays pending, and
        # the failed dial marks the agent offline.
        _make_dial_agent(db, cn, _closed_port())
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        assert _latest_task(cn).state == "pending"
        wait_until(
            lambda: _agent_row(cn).status == "offline",
            timeout=10,
            message="the failed dispatch never marked the agent offline",
        )
        # Phase 2: a fresh dialer = the post-restart state: NO connection
        # entry, and no notify will ever fire for this mission again.
        dialer_module.reset_dialer()
        with FakeAgent(cn) as agent:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent.port
                )
                session.commit()
            dialer = dialer_module._get_dialer()
            # The sweep re-kicks the dispatch: the stranded offer is
            # delivered over the mission dial and accepted (the test
            # triggers no dial of its own).
            wait_task_state(cn, "running")
            offers = [m for m in agent.received if m.get("type") == "mission"]
            assert [o["payload"]["mission_id"] for o in offers] == [mission_id]
            assert agent.signature_results == [True]
            assert _agent_row(cn).status == "online"
            # The delivering connection is the MISSION dial, not a probe:
            # drive another sweep DIRECTLY — the running mission keeps
            # its connection live, so the sweep keeps skipping the agent
            # (no probe connection is ever opened on top).
            _run_sweep(dialer)
            assert len(agent.connection_starts) == 1
            assert dialer._has_live_connection(cn)

    def test_sweep_redial_does_not_double_schedule(
        self, dialer_env, db, user, client, monkeypatch
    ):
        """The sweep's re-kick is idempotent: two sweep passes in quick
        succession schedule at most ONE connection task for the agent.
        The re-kick goes through the same _deliver_offers -> _ensure
        dispatch path the notify hook uses, which reuses a live
        _connections entry instead of creating a second one — the second
        pass sees the entry the first pass created and skips."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        _, token = user
        cn = _unique_cn()
        _make_dial_agent(db, cn, _closed_port())
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        assert _latest_task(cn).state == "pending"
        wait_until(
            lambda: _agent_row(cn).status == "offline",
            timeout=10,
            message="the failed dispatch never marked the agent offline",
        )
        dialer_module.reset_dialer()
        with FakeAgent(cn) as agent:
            with SessionLocal() as session:
                agent_registry.upsert_agent(
                    session, cn, listen_addr="127.0.0.1", listen_port=agent.port
                )
                session.commit()
            dialer = dialer_module._get_dialer()

            async def two_sweeps():
                # Back-to-back passes: the second runs before the first
                # pass's dial could even complete — the sharpest
                # double-scheduling interleaving (the entry the first
                # pass created must make the second pass skip).
                await dialer._agent_probe_sweep()
                await dialer._agent_probe_sweep()

            asyncio.run_coroutine_threadsafe(two_sweeps(), dialer._loop).result(
                timeout=10
            )
            # The re-kick scheduled exactly one connection task: the
            # stranded offer is dispatched exactly once over exactly one
            # connection (a double schedule would open a second
            # connection; a probe would open a frameless one).
            wait_task_state(cn, "running")
            offers = [m for m in agent.received if m.get("type") == "mission"]
            assert [o["payload"]["mission_id"] for o in offers] == [mission_id]
            # A third DIRECT sweep pass: the live connection entry makes
            # it skip (a background pass sees the same) — still exactly
            # one connection, no double schedule.
            _run_sweep(dialer)
            assert len(agent.connection_starts) == 1
            assert dialer._has_live_connection(cn)

    def test_unknown_agent_with_listen_endpoint_is_probed_and_goes_online(
        self, dialer_env, db, monkeypatch
    ):
        """Issue #15: an agent in status "unknown" (CSR issued, agent
        never connected) IS probed once it has a listen endpoint. Its
        endpoint is a REACHABLE FakeAgent listener, so the probe's
        hello-only connection flips it ONLINE — the automatic
        unknown->online transition an installed agent needs (the UI
        blocks dispatch to non-online agents, so a mission-dial hello
        could never happen for it). The probe still dispatches nothing:
        a hello-only connection that immediately closes."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        cn = _unique_cn("agent-unknown")
        with FakeAgent(cn) as agent:
            with SessionLocal() as session:
                # upsert creates rows with status "unknown" (never
                # connected).
                agent_registry.upsert_agent(
                    session,
                    cn,
                    listen_addr="127.0.0.1",
                    listen_port=agent.port,
                )
                session.commit()
            assert _agent_row(cn).status == "unknown"
            dialer_module._get_dialer()
            wait_until(
                lambda: _agent_row(cn).status == "online",
                timeout=15,
                message="the probe never flipped the unknown agent online",
            )
            # The probe hello also refreshed the capability sheet and
            # last_seen (same bookkeeping as a mission dial's hello).
            sheet = _agent_row(cn).capabilities
            assert sheet["agent_id"] == cn
            assert sheet["interfaces"][0]["name"] == "eth0"
            assert _agent_row(cn).last_seen_at is not None
            # The probe sent NOTHING (no offer, no ping).
            assert agent.received == []

    def test_failed_probe_leaves_unknown_agent_unknown(
        self, dialer_env, monkeypatch
    ):
        """The not-yet-installed distinction survives a FAILED probe
        (issue #15): an unknown agent whose endpoint refuses connections
        is now in the probe candidate set, the probe fails, and the
        agent keeps status "unknown" with last_seen untouched — "not
        deployed yet" must never read as "down". A previously-connected
        control agent (same sweep, same failure path) flips offline,
        proving the sweep ran and the failure path executed."""
        monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", 1)
        unknown_cn = _unique_cn("agent-unknown")
        online_cn = _unique_cn("agent-online")
        with SessionLocal() as session:
            agent_registry.upsert_agent(
                session,
                unknown_cn,
                listen_addr="127.0.0.1",
                listen_port=_closed_port(),
            )
            agent_registry.upsert_agent(
                session,
                online_cn,
                listen_addr="127.0.0.1",
                listen_port=_closed_port(),
            )
            agent_registry.mark_online(session, online_cn)
            session.commit()
        assert _agent_row(unknown_cn).status == "unknown"
        dialer_module._get_dialer()
        # The control agent (connected before) flips offline on the
        # first failed probe — the sweep ran over both agents.
        wait_until(
            lambda: _agent_row(online_cn).status == "offline",
            timeout=15,
            message="the control agent was never probed (sweep did not run?)",
        )
        # The never-connected agent keeps "unknown": the failed probe's
        # offline write is guarded by the status (issue #15).
        assert _agent_row(unknown_cn).status == "unknown"
        assert _agent_row(unknown_cn).last_seen_at is None
        # Drive another sweep DIRECTLY over the failing endpoint: the
        # never-connected agent still keeps "unknown", last_seen
        # untouched.
        _run_sweep(dialer_module._get_dialer())
        assert _agent_row(unknown_cn).status == "unknown"
        assert _agent_row(unknown_cn).last_seen_at is None

    def test_probe_disabled_when_interval_nonpositive(
        self, dialer_env, monkeypatch
    ):
        """capture_agent_probe_interval_sec <= 0 disables the probe
        entirely: no probe task and no status change, ever. Each interval
        value gets a FRESH dialer thread (the interval is read when the
        dialer starts)."""
        cn = _unique_cn()
        for interval in (0, -5):
            monkeypatch.setattr(settings, "capture_agent_probe_interval_sec", interval)
            dialer_module.reset_dialer()
            _register_online(cn, _closed_port())
            assert _agent_row(cn).status == "online"
            dialer = dialer_module._get_dialer()
            assert dialer._probe_task is None, "probe task started despite interval <= 0"
            # With no probe task (proven above) and the orphan sweeper
            # disabled suite-wide, nothing exists that could flip the
            # status — the assertion below is an invariant, not a wait.
            assert _agent_row(cn).status == "online", (
                "agent status changed with the probe disabled"
            )
