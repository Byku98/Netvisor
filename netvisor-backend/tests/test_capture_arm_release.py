"""Two-phase synchronized mission start tests (issue #16, slice 1).

The arm/release engine on the dialer: agents accept + PREPARE (no packet
sources opened), NV collects accepts in the in-memory arm registry, and
sends mission_release when every host has settled its arm phase (accepted,
or refused — settled negatively). At capture_arm_timeout_sec the
partial-arm policy fires instead: release the armed hosts, fail the rest
with detail "did not arm within {N}s"; zero armed hosts fail the whole
mission.

Real TLS loopback (the shared FakeAgent from the dialer suite, now
two-phase by default: it answers an offer with accept ONLY and waits for
mission_release before status(running)).
"""


import pytest
from test_capture_dialer import (
    FakeAgent,
    _agent_row,
    _auth_cookie,
    _db_read,
    _latest_mission,
    _latest_task,
    _make_dial_agent,
    _unique_cn,
    wait_task_state,
    wait_until,
)

from src.config import settings
from src.db.engine import SessionLocal
from src.db.models import CaptureAudit
from src.services import agent_registry, capture_audit
from src.services import dialer as dialer_module
from src.services.arm_registry import ARM_REGISTRY


@pytest.fixture(autouse=True)
def _clean_arm_registry():
    """The arm registry is module-level in-memory state shared across
    test files (cross-test pollution): clear it before AND after every
    test in this module, mirroring how the dialer fixture resets the
    dialer singleton its timers ride on."""
    ARM_REGISTRY.clear()
    yield
    ARM_REGISTRY.clear()


def _multi_body(*cns: str) -> dict:
    """A create-mission body with one task per host."""
    return {
        "reason": "investigate prometheus scrape path",
        "duration_sec": 300,
        "tasks": [
            {"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}}
            for cn in cns
        ],
    }


def _make_online_dial_agent(db, cn: str, port: int) -> None:
    """Registry row pointing at the fake agent's listener, marked ONLINE:
    the two-phase create flow targets live agents (the pre-flight check of
    slice 3 hard-blocks missions to non-online agents)."""
    _make_dial_agent(db, cn, port)
    agent_registry.mark_online(db, cn)
    db.commit()


def _audit_rows(mission_id: str, action: str) -> list:
    return _db_read(
        lambda session: session.query(CaptureAudit)
        .filter_by(mission_id=mission_id, action=action)
        .all()
    )


def _releases(agent) -> list[dict]:
    return [m for m in agent.received if m.get("type") == "mission_release"]


# ── Frame builder (pure) ───────────────────────────────────────────────


def test_release_frame_shape():
    """mission_release carries the frame name + mission id and is NOT
    signed (no sig/key_id — the signed offer already authorized the
    mission; PROTOCOL.md §3b)."""
    from src.services import mission_protocol

    message = mission_protocol.build_mission_release("m-123")
    assert message == {"type": "mission_release", "mission_id": "m-123"}


# ── All-armed release ──────────────────────────────────────────────────


def test_all_armed_releases_every_host_in_cn_order(dialer_env, db, user, client):
    """When the LAST accept settles the arm phase, mission_release goes to
    every accepted host's live connection, in sorted CN order
    (deterministic), and the agents' status(running) frames promote the
    tasks."""
    _, token = user
    cn_a, cn_b = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_b) as agent_b:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_b, agent_b.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_b),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        wait_until(
            lambda: len(_releases(agent_a)) == 1 and len(_releases(agent_b)) == 1,
            message="release frame never reached both hosts",
        )
        wait_task_state(cn_a, "running")
        wait_task_state(cn_b, "running")
        mission = _latest_mission(cn_a)
        assert mission.id == mission_id
        assert mission.state == "running"
        # One release audit row per host, cause all_armed.
        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_released")) == 2,
            message="expected one mission_released audit row per host",
        )
        for row in _audit_rows(mission_id, "mission_released"):
            assert row.detail["cause"] == "all_armed"
        # The release moment consumed the arm phase: the entry stays as a
        # TOMBSTONE (one arm phase per mission lifetime — it must never be
        # re-opened), poll for the consumed flag.
        wait_until(
            lambda: (
                (entry := ARM_REGISTRY.get(mission_id)) is not None
                and entry.released
            ),
            message="arm phase never marked consumed after the release moment",
        )


# ── Partial-arm timeout ────────────────────────────────────────────────


def test_partial_arm_releases_armed_and_fails_stragglers(
    dialer_env, db, user, client, monkeypatch
):
    """At the arm timeout: armed hosts are released, never-accepted tasks
    fail with the DISTINCT detail "did not arm within {N}s", and the
    mission stays active for the released hosts."""
    monkeypatch.setattr(settings, "capture_arm_timeout_sec", 1)
    _, token = user
    cn_a, cn_z = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_z, never_accept=True):
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_z, 1)  # no live agent for the straggler
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_z),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        wait_until(
            lambda: len(_releases(agent_a)) == 1,
            message="armed host was not released at the arm timeout",
        )
        wait_task_state(cn_a, "running")

        def straggler_failed():
            task = _latest_task(cn_z)
            return task is not None and task.state == "failed"

        wait_until(straggler_failed, message="straggler task never failed")
        task = _latest_task(cn_z)
        assert task.agent_stats["detail"] == "did not arm within 1s"
        rows = _audit_rows(mission_id, "mission_arm_timeout")
        assert len(rows) == 1
        assert rows[0].agent_cn == cn_z
        assert rows[0].detail["accepted"] is False
        assert rows[0].detail["timeout_sec"] == 1
        # The released host keeps the mission active.
        mission = _latest_mission(cn_a)
        assert mission.state == "running"
        assert mission.ended_at is None


def test_partial_arm_fails_accepted_host_that_lost_its_connection(
    dialer_env, db, user, client, monkeypatch
):
    """Documented reading (issue #16): armed = accepted AND connection
    live at release time. An accepted host whose connection is gone at
    the release moment is NOT released and fails with the same arm
    detail (the audit row records that its accept WAS processed)."""
    monkeypatch.setattr(settings, "capture_arm_timeout_sec", 1)
    _, token = user
    cn_a, cn_z = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_z, never_accept=True) as agent_z:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_z, agent_z.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_z),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        # Agent A accepts (armed) — then its connection disappears BEFORE
        # the arm timeout, so the release moment finds no live connection
        # for it (the mission never fully arms: Z never accepts).
        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_accepted")) == 1,
            message="host A never accepted",
        )
        agent_a.stop()
        wait_until(
            lambda: _agent_row(cn_a).status != "online",
            message="NV never noticed agent_a's connection drop",
        )

        def both_failed():
            a, z = _latest_task(cn_a), _latest_task(cn_z)
            return (
                a is not None
                and z is not None
                and a.state == "failed"
                and z.state == "failed"
            )

        wait_until(both_failed, timeout=20, message="tasks never failed")
        for cn in (cn_a, cn_z):
            assert _latest_task(cn).agent_stats["detail"] == "did not arm within 1s"
        rows = _audit_rows(mission_id, "mission_arm_timeout")
        by_cn = {row.agent_cn: row for row in rows}
        # The accept WAS processed for A — the audit row records it; Z
        # never answered its offer.
        assert by_cn[cn_a].detail["accepted"] is True
        assert by_cn[cn_z].detail["accepted"] is False
        # Zero armed hosts at the timeout -> the whole mission fails.
        mission = _latest_mission(cn_a)
        assert mission.id == mission_id
        assert mission.state == "failed"


def test_zero_armed_timeout_fails_whole_mission(
    dialer_env, db, user, client, monkeypatch
):
    """Zero armed hosts at the timeout: every task fails with the same
    detail, the mission settles to failed and finalizes without a
    session (nothing was captured)."""
    monkeypatch.setattr(settings, "capture_arm_timeout_sec", 1)
    _, token = user
    cn_a, cn_z = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a, never_accept=True), FakeAgent(cn_z, never_accept=True):
        _make_online_dial_agent(db, cn_a, 1)
        _make_online_dial_agent(db, cn_z, 1)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_z),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        def both_failed():
            a, z = _latest_task(cn_a), _latest_task(cn_z)
            return (
                a is not None
                and z is not None
                and a.state == "failed"
                and z.state == "failed"
            )

        wait_until(both_failed, timeout=20, message="tasks never failed")
        for cn in (cn_a, cn_z):
            assert _latest_task(cn).agent_stats["detail"] == "did not arm within 1s"
        mission = _latest_mission(cn_a)
        assert mission.id == mission_id
        assert mission.state == "failed"
        assert mission.ended_at is not None
        # Finalized without a session (zero capture data).
        wait_until(
            lambda: _latest_mission(cn_a).finalized_at is not None,
            message="zero-armed mission never finalized",
        )
        assert mission.session_id is None
        # The release executor drops the entry after its (empty) send
        # loop — poll for it.
        wait_until(
            lambda: ARM_REGISTRY.get(mission_id) is None,
            message="arm entry never dropped after the zero-armed release moment",
        )


# ── Refusal settles the arm phase negatively ──────────────────────────


def test_refusal_settles_arm_phase_and_releases_others(
    dialer_env, db, user, client
):
    """A refused host can never arm: its refusal settles the arm phase
    negatively, so the release fires for the accepted hosts WITHOUT
    waiting for the arm timeout (the timeout would release exactly the
    same set, just capture_arm_timeout_sec later)."""
    _, token = user
    cn_a, cn_r = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(
        cn_r, refuse=("panic_file", "operator says no")
    ) as agent_r:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_r, agent_r.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_r),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        # The release arrives while the arm timer (60 s default) is still
        # sleeping — the refusal settled the phase.
        wait_until(
            lambda: len(_releases(agent_a)) == 1,
            message="armed host not released after the co-host's refusal",
        )
        wait_task_state(cn_a, "running")
        wait_task_state(cn_r, "failed")
        assert _latest_mission(cn_a).state == "running"
        # The refusal settled the phase; the release executor tombstones
        # the entry (consumed, never re-openable) — poll for it.
        wait_until(
            lambda: (
                (entry := ARM_REGISTRY.get(mission_id)) is not None
                and entry.released
            ),
            message="arm entry never tombstoned after the refusal-settled release",
        )


# ── Stop during the arm phase ─────────────────────────────────────────


def test_stop_during_arm_never_releases(dialer_env, db, user, client):
    """A user stop during the arm phase proceeds as today: tasks flip to
    "stopping", the agents confirm, the mission completes — and NO
    mission_release goes out (frozen decision #5), not even to the host
    that already accepted."""
    _, token = user
    cn_a, cn_z = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_z, never_accept=True) as agent_z:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_z, agent_z.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_z),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_accepted")) == 1,
            message="host A never accepted",
        )
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 200

        wait_task_state(cn_a, "stopped")
        wait_task_state(cn_z, "stopped")
        mission = _latest_mission(cn_a)
        assert mission.id == mission_id
        assert mission.state == "completed"
        # No release ever went out, and the arm entry is gone (the
        # terminal status handler drops it after finalize — poll).
        wait_until(
            lambda: ARM_REGISTRY.get(mission_id) is None,
            message="arm entry never dropped after the stop-during-arm completion",
        )
        assert _releases(agent_a) == []
        assert _releases(agent_z) == []


# ── Release-send failure ──────────────────────────────────────────────


def test_release_send_failure_keeps_task_starting(
    dialer_env, db, user, client, monkeypatch
):
    """Release-send-failure semantics (documented, issue #16): the release
    is one-shot — a send error is logged, the task KEEPS its "starting"
    state (no bogus failure flip, no revert to pending), and the agent's
    own release-timeout abort is the safety net. The stop flow still ends
    the mission cleanly afterwards."""
    _, token = user
    cn = _unique_cn()

    async def failing_send(self, mission_id: str):
        raise ConnectionResetError("simulated release send drop")

    monkeypatch.setattr(
        dialer_module.AgentConnection, "send_mission_release", failing_send
    )
    with FakeAgent(cn) as agent:
        _make_online_dial_agent(db, cn, agent.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_released")) == 1,
            message="release decision never audited",
        )
        # The send failed: the task stays "starting" (the agent keeps its
        # prepared mission; its own release-timeout would abort it).
        assert _latest_task(cn).state == "starting"
        assert _latest_mission(cn).state == "running"
        # The connection itself is healthy: a user stop still confirms.
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 200
        wait_task_state(cn, "stopped")
        assert _latest_mission(cn).state == "completed"
        # The entry was dropped at the release moment (before the stop) —
        # poll for it rather than assert, uniform with the other tests.
        wait_until(
            lambda: ARM_REGISTRY.get(mission_id) is None,
            message="arm entry never dropped after the failed-send release",
        )


# ── Registry hygiene ──────────────────────────────────────────────────


def test_registry_cleanup_on_terminal_mission(dialer_env, db, user, client):
    """A mission that goes terminal BEFORE the release moment (every task
    completed here) drops its arm entry promptly — the pending arm timer
    would otherwise wake on a dead entry."""
    _, token = user
    cn = _unique_cn()
    with FakeAgent(cn, auto_complete=True) as agent:
        _make_online_dial_agent(db, cn, agent.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        wait_task_state(cn, "completed")
        assert _latest_mission(cn).state == "completed"
        # The complete handler drops the entry after finalize — poll.
        wait_until(
            lambda: ARM_REGISTRY.get(mission_id) is None,
            message="arm entry never dropped after the mission went terminal",
        )


def test_registry_tracks_expected_hosts(dialer_env, db, user, client):
    """While the arm phase is open, the registry entry carries the
    mission's full host set and the accepted subset (in-memory
    bookkeeping, frozen decision #5)."""
    _, token = user
    cn_a, cn_z = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_z, never_accept=True) as agent_z:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_z, agent_z.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_z),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_accepted")) == 1,
            message="host A never accepted",
        )
        # The accept audit row commits BEFORE the arm registry records it
        # (the accept handler's tail) — poll the registry itself.
        wait_until(
            lambda: cn_a in (
                ARM_REGISTRY.get(mission_id).accepted
                if ARM_REGISTRY.get(mission_id) is not None
                else set()
            ),
            message="the accept never reached the arm registry",
        )
        entry = ARM_REGISTRY.get(mission_id)
        assert entry is not None
        assert entry.expected == {cn_a, cn_z}
        assert entry.accepted == {cn_a}
        assert entry.released is False
        # Stop before the timeout: cleanup without a release (both tasks
        # must be terminal before the aggregate settles and the entry
        # drops).
        client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        wait_task_state(cn_a, "stopped")
        wait_task_state(cn_z, "stopped")
        wait_until(
            lambda: _latest_mission(cn_a).state == "completed",
            message="mission never completed after the stop",
        )
        # The terminal status handler drops the entry after finalize —
        # poll for it.
        wait_until(
            lambda: ARM_REGISTRY.get(mission_id) is None,
            message="arm entry never dropped after the tracked mission completed",
        )


# ── One arm phase per mission lifetime (spec review) ──────────────────


def test_post_release_revert_redispatch_never_re_arms(
    dialer_env, db, user, client
):
    """The instrumented hazard chain (issue #16 spec review): after the
    release moment consumed the arm phase, a send-failure revert flips a
    still-"starting" task back to "pending", the #9 offer-race selection
    makes the RUNNING mission dispatchable for that pending task, and
    the dispatch re-runs _ensure_arm_phase — which must NOT re-open the
    arm phase (ONE arm phase per mission lifetime). A fresh 60 s timer
    here would fail ALREADY-RUNNING captures with "did not arm within
    {N}s" — a data-loss/mission-kill hazard."""
    _, token = user
    cn_hold, cn_run = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_hold, hold_release=True) as agent_hold, FakeAgent(
        cn_run
    ) as agent_run:
        _make_online_dial_agent(db, cn_hold, agent_hold.port)
        _make_online_dial_agent(db, cn_run, agent_run.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_hold, cn_run),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        # Both accept; the release goes to both — hold_release records it
        # without opening (its task stays "starting"), cn_run streams.
        wait_until(
            lambda: len(_audit_rows(mission_id, "mission_accepted")) == 2,
            message="both hosts never accepted",
        )
        wait_until(
            lambda: len(_releases(agent_hold)) == 1
            and len(_releases(agent_run)) == 1,
            message="release frame never reached both hosts",
        )
        wait_task_state(cn_run, "running")
        assert _latest_task(cn_hold).state == "starting"
        # The arm phase is consumed: the entry is a tombstone.
        entry_before = ARM_REGISTRY.get(mission_id)
        assert entry_before is not None and entry_before.released

        # Force the stale-revert hole deterministically: a mission_offered
        # audit row NEWER than the accept row makes _offer_reached_agent
        # read False (a re-dispatch's own offered row shadowing the old
        # accept), so the revert flips the "starting" task back to
        # "pending" even though the agent took the offer.
        with SessionLocal() as session:
            capture_audit.record_audit(
                session,
                "mission_offered",
                mission_id=mission_id,
                agent_cn=cn_hold,
                detail={"synthetic": True},
            )
            session.commit()
        dialer_module._revert_unsent_offers(cn_hold, [mission_id])
        assert _latest_task(cn_hold).state == "pending"

        # The #9 selection: the running mission is dispatchable for the
        # reverted pending task -> the dispatch re-runs
        # _ensure_arm_phase, which must keep the tombstone (no
        # re-registration, no re-armed timer).
        dispatch = dialer_module._pending_offers(cn_hold)
        assert [m for m, _env in dispatch] == [mission_id]
        entry_after = ARM_REGISTRY.get(mission_id)
        assert entry_after is entry_before  # same object: no re-register
        assert entry_after.released is True  # still consumed
        assert entry_after.timer is None  # no re-armed arm-timeout timer

        # The re-offered task proceeds WITHOUT a new arm phase: the
        # agent's re-accept records nothing release-worthy, the RUNNING
        # co-host is untouched, and no arm-timeout audit row ever appears.
        dialer_module._handle_mission_accept(cn_hold, mission_id)
        assert _latest_task(cn_hold).state == "starting"
        assert _latest_task(cn_run).state == "running"
        assert _audit_rows(mission_id, "mission_arm_timeout") == []
        assert ARM_REGISTRY.get(mission_id) is entry_before

        # Clean stop: both tasks terminal, mission completed.
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 200
        wait_task_state(cn_hold, "stopped")
        wait_task_state(cn_run, "stopped")
        wait_until(
            lambda: _latest_mission(cn_hold).state == "completed",
            message="mission never completed after the clean stop",
        )


# ── Per-mission byte budget on the wire (#29) ─────────────────────────


def test_offer_max_bytes_splits_mission_budget(
    dialer_env, db, user, client, monkeypatch
):
    """The OFFER carries each host's slice of the mission's byte budget
    (issue #29, frozen decision #7): a 2-host mission offers
    min(per-agent cap, total // 2) per host — here 150 MiB / 2 = 75 MiB,
    below the 100 MiB per-agent ceiling."""
    monkeypatch.setattr(settings, "capture_max_mission_bytes", 100 * 1024 * 1024)
    monkeypatch.setattr(settings, "capture_max_mission_bytes_total", 150 * 1024 * 1024)
    _, token = user
    cn_a, cn_b = _unique_cn("agent-aaa"), _unique_cn("agent-zzz")
    with FakeAgent(cn_a) as agent_a, FakeAgent(cn_b) as agent_b:
        _make_online_dial_agent(db, cn_a, agent_a.port)
        _make_online_dial_agent(db, cn_b, agent_b.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn_a, cn_b),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        wait_task_state(cn_a, "running")
        for agent in (agent_a, agent_b):
            offers = [m for m in agent.received if m.get("type") == "mission"]
            assert len(offers) == 1
            assert offers[0]["payload"]["max_bytes"] == 75 * 1024 * 1024


# ── Deterministic single-host release (ordering sanity) ───────────────


def test_single_host_release_immediately_after_accept(dialer_env, db, user, client):
    """One host: the release follows the accept directly (all-armed with a
    single task), on the SAME connection the offer went out on."""
    _, token = user
    cn = _unique_cn()
    with FakeAgent(cn) as agent:
        _make_online_dial_agent(db, cn, agent.port)
        resp = client.post(
            "/api/capture/missions",
            json=_multi_body(cn),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]
        wait_task_state(cn, "running")
        assert _releases(agent) == [
            {"type": "mission_release", "mission_id": mission_id}
        ]
        # Frame order on the wire: offer -> accept -> release -> running.
        types = [m.get("type") for m in agent.received]
        assert types.index("mission") < types.index("mission_release")
        rows = _audit_rows(mission_id, "mission_released")
        assert len(rows) == 1
        assert rows[0].detail["cause"] == "all_armed"
        # The release executor tombstones the entry after the send —
        # poll for the consumed flag.
        wait_until(
            lambda: (
                (entry := ARM_REGISTRY.get(mission_id)) is not None
                and entry.released
            ),
            message="arm entry never tombstoned after the single-host release",
        )
