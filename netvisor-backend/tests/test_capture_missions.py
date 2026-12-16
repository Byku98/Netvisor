"""Mission service + API + signed offers (Branch 2 slice 2).

The canonical-payload constants mirror tests/test_capture_ca.py (the
literal pinned by netvisor-agent/internal/signature/signature_test.go) —
the envelope builder must sign EXACTLY those bytes (PROTOCOL.md §3).
"""

import base64
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi import HTTPException

from src.config import settings
from src.db.models import (
    CaptureAgent,
    CaptureAudit,
    CaptureMission,
    CaptureMissionTask,
)
from src.db.models import (
    Session as SessionModel,
)
from src.services import (
    agent_registry,
    capture_ca,
    capture_lifecycle,
    mission_live,
    mission_protocol,
    mission_service,
)
from src.services import dialer as dialer_module
from src.services.dialer import notify_mission_created, notify_mission_stop

# Same literal as tests/test_capture_ca.py (Go signature test's expected
# canonical string). MUST NOT drift — it is the wire contract.
GO_PINNED_CANONICAL = (
    '{"mission_id":"11111111-2222-3333-4444-555555555555","host":"host-a",'
    '"owner":"alice","reason":"investigate prometheus scrape path",'
    '"interfaces":["eth0","ens3"],"filter":{"proto":"tcp","ports":[443,9090],'
    '"hosts":["10.0.0.5"]},"window_start":"2026-12-02T10:00:00Z",'
    '"window_end":"2026-12-02T10:05:00Z","max_bytes":104857600,'
    '"chunk_seconds":5,"issued_at":"2026-12-02T09:59:00Z"}'
)

GO_PINNED_PAYLOAD = {
    "mission_id": "11111111-2222-3333-4444-555555555555",
    "host": "host-a",
    "owner": "alice",
    "reason": "investigate prometheus scrape path",
    "interfaces": ["eth0", "ens3"],
    "filter": {"proto": "tcp", "ports": [443, 9090], "hosts": ["10.0.0.5"]},
    "window_start": "2026-12-02T10:00:00Z",
    "window_end": "2026-12-02T10:05:00Z",
    "max_bytes": 104857600,
    "chunk_seconds": 5,
    "issued_at": "2026-12-02T09:59:00Z",
}

DEFAULT_MANIFEST = {
    "approved_ports": [443, 9090],
    "approved_interfaces": ["eth0", "ens3"],
    "allow_unfiltered_capture": False,
}

DEFAULT_CAPABILITIES = {
    "protocol": 1,
    "agent_id": "set-by-helper",
    "interfaces": [
        {"name": "eth0", "ifindex": 2, "mtu": 1500, "ips": ["10.0.0.5"]},
        {"name": "ens3", "ifindex": 3, "mtu": 1500, "ips": ["10.0.1.5"]},
    ],
}


@pytest.fixture()
def capture_env(tmp_path, monkeypatch):
    """Isolated capture material dir + cold signing-key cache."""
    ca_dir = tmp_path / "capture-ca"
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_cert", None)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    capture_ca.reset_capture_ca_cache()
    yield ca_dir
    capture_ca.reset_capture_ca_cache()


def _unique_cn(prefix: str = "worker") -> str:
    """Unique agent CN per test.

    The test DB is shared across all tests in an xdist worker process and
    route commits PERSIST (the db fixture rollback can't undo them), so
    fixed identities like "worker-01" would collide across tests.
    """
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _auth_cookie(token: str) -> dict:
    """JWT auth cookie for the owner-scoped mission endpoints (JWT cookie
    auth, unlike the CSR endpoint's Bearer deploy token)."""
    return {"access_token": token}


def _make_agent(
    db,
    cn: str,
    *,
    listen: bool = True,
    manifest: dict | None = DEFAULT_MANIFEST,
    capabilities: dict | None = DEFAULT_CAPABILITIES,
    online: bool = True,
):
    """Register an agent row directly (CSR flow bypassed for brevity).

    online=True (default) marks the agent ONLINE: the create-mission
    pre-flight (issue #16, frozen decision #6) hard-blocks missions to
    non-online agents, so every test that expects a mission to be
    CREATED targets an online agent; tests that exercise the pre-flight
    failure pass online=False (or omit the row entirely)."""
    if listen:
        agent_registry.upsert_agent(db, cn, listen_addr="10.0.0.5", listen_port=9443)
    else:
        agent_registry.upsert_agent(db, cn)
    agent = agent_registry.get_agent(db, cn)
    agent.approved_manifest = manifest
    agent.capabilities = capabilities
    if online:
        agent_registry.mark_online(db, cn)
    db.commit()
    return agent


def _task_body(
    cn: str,
    *,
    proto: str = "tcp",
    ports: list[int] | tuple[int, ...] | None = (443,),
    hosts: list[str] | None = None,
    capture_all: bool = False,
    interfaces: list[str] | None = None,
) -> dict:
    """One task of a create-mission body; filter kwargs go INTO the filter."""
    flt = {
        "proto": proto,
        "ports": list(ports) if ports is not None else None,
        "hosts": hosts,
        "capture_all": capture_all,
    }
    task = {"agent_cn": cn, "filter": flt}
    if interfaces is not None:
        task["interfaces"] = interfaces
    return task


def _mission_body(cn: str, *, reason: str = "investigate prometheus scrape path",
                  duration_sec: int | None = None, **task_kwargs) -> dict:
    """Create-mission body; task_kwargs (ports/hosts/interfaces/...) are
    forwarded into the single task."""
    body = {"reason": reason, "tasks": [_task_body(cn, **task_kwargs)]}
    if duration_sec is not None:
        body["duration_sec"] = duration_sec
    return body


def _make_user(db):
    """A second user for ownership tests (the `user` fixture is cached per
    test, so a second distinct user must be created explicitly)."""
    from src.auth.jwt import create_access_token
    from src.db.models import User

    suffix = uuid.uuid4().hex[:8]
    u = User(username=f"tester-{suffix}", email=f"tester-{suffix}@example.com")
    db.add(u)
    db.commit()
    return u, create_access_token(u.id)


def _assert_pre_flight(resp, cn: str, reason_fragment: str) -> None:
    """The create-mission pre-flight 400 shape (issue #16, frozen
    decision #6): a per-host reason list with exactly this host's
    failure."""
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert isinstance(detail, list), detail
    assert detail == [{"agent_cn": cn, "reason": reason_fragment}]


# ── Create endpoint ────────────────────────────────────────────────────


class TestCreateMissionEndpoint:
    def test_happy_path_creates_pending_mission_and_audit(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user

        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, duration_sec=300, ports=[9090, 443],
                               hosts=["10.0.0.10", "10.0.0.5"]),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["state"] == "pending"
        assert data["reason"] == "investigate prometheus scrape path"
        assert data["requested_duration_sec"] == 300
        assert data["bundled_bytes"] == 0
        assert data["started_at"] is None and data["ended_at"] is None
        assert len(data["tasks"]) == 1
        task = data["tasks"][0]
        assert task["agent_cn"] == cn
        assert task["state"] == "pending"
        # filter_json stored canonically sorted for reproducibility.
        assert task["filter_json"]["ports"] == [443, 9090]
        assert task["filter_json"]["hosts"] == ["10.0.0.10", "10.0.0.5"]  # lexicographic

        mission_id = data["id"]
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.owner_user_id == owner.id
        assert mission.state == "pending"
        assert mission.window_start is None and mission.window_end is None
        stored_task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert stored_task.state == "pending"

        audit = db.query(CaptureAudit).filter_by(
            action="mission_created", mission_id=mission_id
        ).one()
        assert audit.actor_user_id == owner.id
        assert audit.detail["duration_sec"] == 300
        assert audit.detail["tasks"][0]["agent_cn"] == cn
        assert audit.detail["tasks"][0]["filter"]["ports"] == [443, 9090]

    def test_401_without_auth_cookie(self, client, db):
        resp = client.post(
            "/api/capture/missions", json=_mission_body(_unique_cn())
        )
        assert resp.status_code == 401

    def test_default_duration_applied(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 777)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        assert resp.json()["requested_duration_sec"] == 777


class TestCreateMissionValidation:
    def test_400_empty_reason(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, reason="   "),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "reason must not be empty"

    def test_400_duration_zero(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 100)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, duration_sec=0),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400

    def test_400_duration_over_cap(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 100)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, duration_sec=101),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400
        assert "capture_max_mission_duration_sec=100" in resp.json()["detail"]

    def test_400_unknown_agent(self, client, db, user):
        _, token = user
        ghost = _unique_cn("ghost")
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(ghost),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400
        _assert_pre_flight(resp, ghost, f"unknown agent CN={ghost}")

    def test_400_agent_without_listen_endpoint(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn, listen=False)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        _assert_pre_flight(resp, cn, f"agent {cn} has no listen endpoint")

    def test_400_agent_without_manifest(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn, manifest=None)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        _assert_pre_flight(resp, cn, f"agent {cn} has no approved manifest")

    def test_400_empty_ports_derived_capture_all_without_permission(
        self, client, db, user
    ):
        # v1.14.3: empty ports DERIVES capture_all (the UI no longer sends
        # a checkbox) — with the manifest refusing unfiltered capture the
        # mission is rejected exactly like an explicit capture_all=true.
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=None),
            cookies=_auth_cookie(token),
        )
        _assert_pre_flight(
            resp, cn, f"unfiltered capture not allowed for agent {cn}"
        )

    def test_201_empty_selection_captures_everything(self, client, db, user):
        # v1.14.3: EMPTY selection = capture everything — no interfaces,
        # no ports (capture_all derived), manifest allows unfiltered.
        cn = _unique_cn()
        _make_agent(
            db, cn, manifest={**DEFAULT_MANIFEST, "allow_unfiltered_capture": True}
        )
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=None, interfaces=None),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        task = resp.json()["tasks"][0]
        # interfaces null is accepted (all approved, agent-resolved) and
        # the stored filter records the DERIVED capture_all.
        assert task["interfaces"] is None
        assert task["filter_json"] == {
            "proto": "tcp",
            "ports": None,
            "hosts": None,
            "capture_all": True,
        }

    def test_201_null_interfaces_accepted_with_port_filter(self, client, db, user):
        # interfaces=null + explicit ports = that port on ALL approved
        # interfaces (agent resolves); NV must not refuse the null set.
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, interfaces=None),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 201
        task = resp.json()["tasks"][0]
        assert task["interfaces"] is None
        assert task["filter_json"]["ports"] == [443]
        assert task["filter_json"]["capture_all"] is False

    def test_400_unapproved_port(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=[22]),
            cookies=_auth_cookie(token),
        )
        _assert_pre_flight(resp, cn, f"port 22 not approved for agent {cn}")

    def test_400_capture_all_without_manifest_permission(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=None, capture_all=True),
            cookies=_auth_cookie(token),
        )
        _assert_pre_flight(
            resp, cn, f"unfiltered capture not allowed for agent {cn}"
        )

    def test_400_mixed_address_family_hosts(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, hosts=["10.0.0.5", "fd00::5"]),
            cookies=_auth_cookie(token),
        )
        _assert_pre_flight(resp, cn, "filter hosts must be a single address family")

    def test_400_cidr_host_rejected(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, hosts=["10.0.0.0/24"]),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400
        assert "not a bare IP address" in resp.json()["detail"][0]["reason"]

    def test_400_interface_not_reported(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, interfaces=["eth1"]),
            cookies=_auth_cookie(token),
        )
        _assert_pre_flight(resp, cn, f"interface eth1 not reported by agent {cn}")

    def test_400_agent_without_capabilities_rejects_interfaces(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn, capabilities=None)
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, interfaces=["eth0"]),
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 400
        assert (
            f"interface eth0 not reported by agent {cn}"
            in resp.json()["detail"][0]["reason"]
        )

    def test_400_duplicate_agent_cn(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        body = _mission_body(cn)
        body["tasks"] = [_task_body(cn), _task_body(cn)]
        resp = client.post(
            "/api/capture/missions", json=body, cookies=_auth_cookie(token)
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == f"duplicate agent CN={cn}"

    def test_422_empty_tasks(self, client, db, user):
        _, token = user
        resp = client.post(
            "/api/capture/missions",
            json={"reason": "x", "tasks": []},
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 422


class TestPreFlight:
    """The create-mission pre-flight hard block (issue #16, frozen
    decision #6): agent status must be "online" per task, failures come
    back as a per-host reason list."""

    def test_400_agent_not_online(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn, online=False)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        _assert_pre_flight(resp, cn, "agent not online (status: unknown)")

    def test_400_offline_agent(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn, online=False)
        agent_registry.mark_offline(db, cn)
        db.commit()
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        _assert_pre_flight(resp, cn, "agent not online (status: offline)")

    def test_400_collects_every_failing_host(self, client, db, user):
        """The reason list covers ALL failing hosts in task order (the UI
        shows each host's own reason)."""
        cn_offline = _unique_cn()
        _make_agent(db, cn_offline, online=False)
        ghost = _unique_cn("ghost")
        _, token = user
        reason = f"multi-host pre-flight {uuid.uuid4().hex[:8]}"
        body = {
            "reason": reason,
            "tasks": [
                {"agent_cn": cn_offline, "filter": {"proto": "tcp", "ports": [443]}},
                {"agent_cn": ghost, "filter": {"proto": "tcp", "ports": [443]}},
            ],
        }
        resp = client.post(
            "/api/capture/missions", json=body, cookies=_auth_cookie(token)
        )
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail == [
            {"agent_cn": cn_offline, "reason": "agent not online (status: unknown)"},
            {"agent_cn": ghost, "reason": f"unknown agent CN={ghost}"},
        ]
        # Nothing was written (the reason is unique to this test — the
        # suite shares one DB).
        assert (
            db.query(CaptureMission).filter_by(reason=reason).first() is None
        )

    def test_400_hosts_cap_exceeded(self, client, db, user, monkeypatch):
        """capture_max_hosts_per_mission (issue #29, frozen decision #7)
        is a mission-level 400 with a plain string detail."""
        monkeypatch.setattr(settings, "capture_max_hosts_per_mission", 2)
        cn_a, cn_b, cn_c = _unique_cn(), _unique_cn(), _unique_cn()
        _make_agent(db, cn_a)
        _make_agent(db, cn_b)
        _make_agent(db, cn_c)
        _, token = user
        body = {
            "reason": "too many hosts",
            "tasks": [
                {"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}}
                for cn in (cn_a, cn_b, cn_c)
            ],
        }
        resp = client.post(
            "/api/capture/missions", json=body, cookies=_auth_cookie(token)
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == (
            "mission exceeds capture_max_hosts_per_mission=2 (got 3 tasks)"
        )

    def test_201_at_hosts_cap(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_hosts_per_mission", 2)
        cn_a, cn_b = _unique_cn(), _unique_cn()
        _make_agent(db, cn_a)
        _make_agent(db, cn_b)
        _, token = user
        body = {
            "reason": "at the cap",
            "tasks": [
                {"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}}
                for cn in (cn_a, cn_b)
            ],
        }
        resp = client.post(
            "/api/capture/missions", json=body, cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        assert len(resp.json()["tasks"]) == 2


class TestConcurrencyCap:
    def test_409_when_cap_reached(self, client, db, user, monkeypatch):
        monkeypatch.setattr(dialer_module, "notify_mission_created", lambda _id: None)
        monkeypatch.setattr(settings, "capture_max_concurrent_per_agent", 2)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        for _ in range(2):
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == f"agent {cn} busy: concurrency cap 2 reached"

    def test_terminal_tasks_free_the_slot(self, client, db, user, monkeypatch):
        monkeypatch.setattr(dialer_module, "notify_mission_created", lambda _id: None)
        monkeypatch.setattr(settings, "capture_max_concurrent_per_agent", 1)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        # First mission's task turns terminal -> the slot frees up.
        task = db.query(CaptureMissionTask).filter_by(agent_cn=cn).one()
        task.state = "completed"
        db.commit()
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201


# ── Ownership (decision #21) + list/detail/stop ────────────────────────


class TestMissionOwnership:
    def test_second_user_cannot_see_or_stop(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user

        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        mission_id = resp.json()["id"]

        other, other_token = _make_user(db)
        assert other.id != owner.id

        resp = client.get(
            f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(other_token)
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Mission not found"

        resp = client.get("/api/capture/missions", cookies=_auth_cookie(other_token))
        assert resp.status_code == 200
        assert all(m["id"] != mission_id for m in resp.json())

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop",
            cookies=_auth_cookie(other_token),
        )
        assert resp.status_code == 404

    def test_owner_sees_mission_in_list_newest_first(self, client, db, user, monkeypatch):
        monkeypatch.setattr(dialer_module, "notify_mission_created", lambda _id: None)
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        ids = []
        for _ in range(2):
            resp = client.post(
                "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
            )
            assert resp.status_code == 201
            ids.append(resp.json()["id"])
        resp = client.get("/api/capture/missions", cookies=_auth_cookie(token))
        assert resp.status_code == 200
        returned = [m["id"] for m in resp.json() if m["id"] in ids]
        assert returned == list(reversed(ids))  # newest first


class TestMissionStop:
    def test_stop_requests_and_audits(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        mission_id = resp.json()["id"]

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 200
        assert resp.json()["id"] == mission_id

        audit = db.query(CaptureAudit).filter_by(
            action="mission_stop_requested", mission_id=mission_id
        ).one()
        assert audit.actor_user_id == owner.id
        assert audit.detail["hosts"] == [cn]
        # Stop flips the tasks to the NV-internal "stopping" state (the
        # stop survives reconnects; the agent's status frames drive the
        # terminal transition, so the MISSION row state is untouched).
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "stopping"
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "pending"

    def test_stop_after_terminal_is_409(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        mission_id = resp.json()["id"]
        assert client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        ).status_code == 200
        # The dialer slice will move the mission to a terminal state via
        # the agent's mission_status frames; simulate that outcome here
        # (stop itself never flips states).
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        mission.state = "stopped"
        mission.ended_at = datetime.now(UTC)
        db.commit()
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "mission already stopped"

    def test_404_unknown_mission(self, client, db, user):
        _, token = user
        resp = client.post(
            f"/api/capture/missions/{uuid.uuid4()}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 404

    def test_stop_force_settles_stranded_aggregate(self, client, db, user, monkeypatch):
        """Issue #21: a mission stranded ACTIVE (state "running") with
        every task ALREADY terminal used to swallow the stop as a 200
        no-op — the flip loop had nothing to flip and the mission never
        settled (field evidence: b34c6b35..., three accepted stops over
        2+ h). The stop now force-settles the aggregate and runs the
        shared finalize tail; the response carries the settled state and
        a second stop meets the honest 409."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission = CaptureMission(
            owner_user_id=owner.id, reason="x", state="running"
        )
        db.add(mission)
        db.flush()
        mission_id = mission.id  # the PK exists after flush
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn, filter_json={}, state="stopped"
            )
        )
        db.commit()

        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 200
        # The response reflects the SETTLED aggregate (all tasks terminal
        # "stopped", none user-stopped -> worst outcome "stopped").
        body = resp.json()
        assert body["state"] == "stopped"
        assert body["ended_at"] is not None
        # No stored chunks: the shared finalize semantics finalize WITHOUT
        # a session (permanent no-data condition).
        assert body["session_id"] is None

        # The route committed in its own session; drop the objects this
        # session cached at setup (a re-query would not overwrite a live
        # identity-map instance) before asserting the committed outcome.
        db.expire_all()
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "stopped"
        assert mission.ended_at is not None
        assert mission.finalized_at is not None  # the finalize path ran
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "stopped"  # terminal rows are immutable
        audit = db.query(CaptureAudit).filter_by(
            action="mission_stop_requested", mission_id=mission_id
        ).one()
        assert audit.actor_user_id == owner.id
        finalized = db.query(CaptureAudit).filter_by(
            action="mission_finalized", mission_id=mission_id
        ).one()
        assert finalized.detail["state"] == "stopped"
        assert finalized.detail["session_id"] is None
        # The terminal state was pushed onto the live feed immediately
        # (an open SSE stream closes on exactly this status event).
        assert (mission_id, "stopped", None) in published

        # Second stop on the now-terminal mission: the honest 409.
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "mission already stopped"

    def test_stop_with_active_tasks_flips_without_force_settle(
        self, client, db, user, monkeypatch
    ):
        """The normal stop flow is unchanged (issue #21 only covers the
        all-terminal shape): a running task flips to the NV-internal
        "stopping", the aggregate stays active, and neither the finalize
        nor the live-feed publish fires."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        finalize_calls: list[str] = []
        monkeypatch.setattr(
            capture_lifecycle,
            "finalize_terminal_mission",
            lambda mission_id, retry=False: finalize_calls.append(mission_id),
        )
        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission = CaptureMission(
            owner_user_id=owner.id, reason="x", state="running"
        )
        db.add(mission)
        db.flush()
        mission_id = mission.id  # the PK exists after flush
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn, filter_json={}, state="running"
            )
        )
        db.commit()

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 200
        assert resp.json()["state"] == "running"
        # The route committed in its own session; drop the objects this
        # session cached at setup (a re-query would not overwrite a live
        # identity-map instance) before asserting the committed outcome.
        db.expire_all()
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "stopping"
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "running"  # aggregate untouched
        assert mission.ended_at is None
        assert mission.finalized_at is None
        assert finalize_calls == []  # no force-settle tail
        assert published == []

    def test_stop_pending_mission_with_pending_tasks_unchanged(
        self, client, db, user, monkeypatch
    ):
        """A pending mission with all tasks pending stops unchanged: the
        tasks flip to "stopping" (the stop survives reconnects), the
        aggregate stays "pending", and the force-settle must NOT fire
        ("pending" is an active task state, not terminal)."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        finalize_calls: list[str] = []
        monkeypatch.setattr(
            capture_lifecycle,
            "finalize_terminal_mission",
            lambda mission_id, retry=False: finalize_calls.append(mission_id),
        )
        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission = CaptureMission(
            owner_user_id=owner.id, reason="x", state="pending"
        )
        db.add(mission)
        db.flush()
        mission_id = mission.id  # the PK exists after flush
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn, filter_json={}, state="pending"
            )
        )
        db.commit()

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop", cookies=_auth_cookie(token)
        )
        assert resp.status_code == 200
        assert resp.json()["state"] == "pending"
        # The route committed in its own session; drop the objects this
        # session cached at setup (a re-query would not overwrite a live
        # identity-map instance) before asserting the committed outcome.
        db.expire_all()
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "stopping"
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "pending"  # aggregate untouched
        assert mission.ended_at is None
        assert mission.finalized_at is None
        assert finalize_calls == []  # no force-settle tail
        assert published == []


class TestMissionTaskStop:
    """Per-host stop endpoint (issue #32): ONLY the targeted host's task
    flips to "stopping"; the whole-mission stop above (STOP ALL) is
    untouched."""

    def test_per_task_stop_flips_only_the_targeted_task(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        dispatched: list[tuple] = []
        monkeypatch.setattr(
            dialer_module,
            "notify_mission_stop_task",
            lambda cn, mid: dispatched.append((cn, mid)),
        )
        cn1, cn2 = _unique_cn(), _unique_cn()
        _make_agent(db, cn1)
        _make_agent(db, cn2)
        owner, token = user
        mission = CaptureMission(owner_user_id=owner.id, reason="x", state="running")
        db.add(mission)
        db.flush()
        mission_id = mission.id  # the PK exists after flush
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn1, filter_json={}, state="running"
            )
        )
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn2, filter_json={}, state="running"
            )
        )
        db.commit()

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop/{cn1}",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 200
        # The route committed in its own session; drop the objects this
        # session cached at setup before asserting the committed outcome
        # (same pattern as the whole-mission stop tests).
        db.expire_all()
        task1 = (
            db.query(CaptureMissionTask)
            .filter_by(mission_id=mission_id, agent_cn=cn1)
            .one()
        )
        task2 = (
            db.query(CaptureMissionTask)
            .filter_by(mission_id=mission_id, agent_cn=cn2)
            .one()
        )
        assert task1.state == "stopping"  # the targeted host flips...
        assert task2.state == "running"  # ...the other host does not
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "running"  # aggregate still active
        assert mission.ended_at is None
        assert mission.finalized_at is None
        # Dispatch reached ONLY the targeted agent.
        assert dispatched == [(cn1, mission_id)]
        # The per-task audit row: same kind as the whole-mission stop,
        # but with agent_cn set and only that host in the detail.
        audit = db.query(CaptureAudit).filter_by(
            action="mission_stop_requested", mission_id=mission_id
        ).one()
        assert audit.actor_user_id == owner.id
        assert audit.agent_cn == cn1
        assert audit.detail["hosts"] == [cn1]

    def test_per_task_stop_404_unknown_agent_or_mission(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        monkeypatch.setattr(dialer_module, "notify_mission_stop_task", lambda cn, mid: None)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission = CaptureMission(owner_user_id=owner.id, reason="x", state="running")
        db.add(mission)
        db.flush()
        mission_id = mission.id
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn, filter_json={}, state="running"
            )
        )
        db.commit()

        # Unknown agent_cn on an own mission: 404, nothing flipped.
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop/{_unique_cn('stranger')}",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Host not part of this mission"
        db.expire_all()
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "running"

        # Unknown mission id: the same 404 shape as the other mission
        # endpoints (no existence leak).
        resp = client.post(
            f"/api/capture/missions/{uuid.uuid4()}/stop/{cn}",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Mission not found"

    def test_per_task_stop_409_when_task_terminal_no_force_settle(
        self, client, db, user, monkeypatch
    ):
        """A terminal TARGETED task is an honest 409 with NO
        stranded-aggregate force-settle (issue #32): even the stranded
        ACTIVE aggregate whose every task already reads terminal — the
        shape the whole-mission stop force-settles (#21) — is left
        as-is here; that heal stays whole-mission-only."""
        finalize_calls: list[str] = []
        monkeypatch.setattr(
            capture_lifecycle,
            "finalize_terminal_mission",
            lambda mission_id, retry=False: finalize_calls.append(mission_id),
        )
        published: list[tuple] = []
        monkeypatch.setattr(
            mission_live, "publish_status", lambda *args, **kw: published.append(args)
        )
        monkeypatch.setattr(dialer_module, "notify_mission_stop_task", lambda cn, mid: None)
        cn1, cn2 = _unique_cn(), _unique_cn()
        _make_agent(db, cn1)
        _make_agent(db, cn2)
        owner, token = user
        mission = CaptureMission(owner_user_id=owner.id, reason="x", state="running")
        db.add(mission)
        db.flush()
        mission_id = mission.id
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn1, filter_json={}, state="completed"
            )
        )
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn2, filter_json={}, state="stopped"
            )
        )
        db.commit()

        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop/{cn1}",
            cookies=_auth_cookie(token),
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "task already completed"
        db.expire_all()
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        assert mission.state == "running"  # NOT settled
        assert mission.ended_at is None
        assert mission.finalized_at is None
        tasks = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).all()
        assert sorted(t.state for t in tasks) == ["completed", "stopped"]
        assert finalize_calls == []  # no force-settle tail
        assert published == []
        # The refused stop wrote no audit row.
        assert (
            db.query(CaptureAudit)
            .filter_by(action="mission_stop_requested", mission_id=mission_id)
            .count()
            == 0
        )

    def test_second_user_cannot_per_task_stop(self, client, db, user, monkeypatch):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        monkeypatch.setattr(dialer_module, "notify_mission_stop_task", lambda cn, mid: None)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission = CaptureMission(owner_user_id=owner.id, reason="x", state="running")
        db.add(mission)
        db.flush()
        mission_id = mission.id
        db.add(
            CaptureMissionTask(
                mission_id=mission_id, agent_cn=cn, filter_json={}, state="running"
            )
        )
        db.commit()

        _, other_token = _make_user(db)
        resp = client.post(
            f"/api/capture/missions/{mission_id}/stop/{cn}",
            cookies=_auth_cookie(other_token),
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Mission not found"
        db.expire_all()
        task = db.query(CaptureMissionTask).filter_by(mission_id=mission_id).one()
        assert task.state == "running"  # untouched


class TestMissionSessionFilename:
    """MissionOut.session_filename: the finalized session's ACTUAL display
    filename (with the date-dedupe suffix), resolved from the session row
    so the UI shows the final name without an extra API call."""

    def test_finalized_mission_carries_the_session_filename(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission_id = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        ).json()["id"]

        # Finalize bookkeeping, done by capture_lifecycle in production:
        # the created session row (dedupe-suffixed display name) + the
        # mission linkage.
        session_row = SessionModel(
            id=str(uuid.uuid4()),
            user_id=owner.id,
            filename="nightly sweep (07.12.2026) [mission deadbeef]",
            pcap_path="pcapstore/unused",
        )
        db.add(session_row)
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        mission.session_id = session_row.id
        mission.finalized_at = datetime.now(UTC)
        db.commit()

        detail = client.get(
            f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
        ).json()
        assert detail["session_id"] == session_row.id
        assert detail["session_filename"] == session_row.filename
        listed = next(
            m
            for m in client.get(
                "/api/capture/missions", cookies=_auth_cookie(token)
            ).json()
            if m["id"] == mission_id
        )
        assert listed["session_filename"] == session_row.filename

    def test_unfinalized_mission_session_filename_is_null(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        )
        assert resp.status_code == 201
        assert resp.json()["session_id"] is None
        assert resp.json()["session_filename"] is None
        mission_id = resp.json()["id"]
        detail = client.get(
            f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
        ).json()
        assert detail["session_filename"] is None

    def test_session_filename_null_when_session_row_is_gone(
        self, client, db, user, monkeypatch
    ):
        """The mission linkage (session_id) survives session deletion by
        design; a vanished row answers filename null, never a 500."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        mission_id = client.post(
            "/api/capture/missions", json=_mission_body(cn), cookies=_auth_cookie(token)
        ).json()["id"]
        mission = db.query(CaptureMission).filter_by(id=mission_id).one()
        mission.session_id = str(uuid.uuid4())  # points nowhere
        mission.finalized_at = datetime.now(UTC)
        db.commit()
        detail = client.get(
            f"/api/capture/missions/{mission_id}", cookies=_auth_cookie(token)
        ).json()
        assert detail["session_id"]  # linkage kept
        assert detail["session_filename"] is None


# ── Agent list (GET /api/capture/agents, FE milestone A) ───────────────


class TestListCaptureAgents:
    def test_401_without_auth_cookie(self, client):
        resp = client.get("/api/capture/agents")
        assert resp.status_code == 401

    def test_empty_registry_returns_empty_list(self, client, db, user):
        # Route commits persist in the shared test DB, so clear the
        # registry first (every other test creates its own unique CNs).
        db.query(CaptureAgent).delete()
        db.commit()
        _, token = user
        resp = client.get("/api/capture/agents", cookies=_auth_cookie(token))
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_returns_capability_manifest_and_connection_state(
        self, client, db, user
    ):
        cn = _unique_cn()
        # The list endpoint's serialization contract is pinned on a row
        # that NEVER connected: not online (the create-mission pre-flight
        # would reject it anyway) and no last_seen yet.
        _make_agent(db, cn, online=False)
        _, token = user
        resp = client.get("/api/capture/agents", cookies=_auth_cookie(token))
        assert resp.status_code == 200
        row = next(a for a in resp.json() if a["cn"] == cn)
        # Registered but never connected -> unknown, no last_seen yet.
        assert row["status"] == "unknown"
        assert row["last_seen_at"] is None
        assert row["display_hostname"] is None
        assert row["listen_addr"] == "10.0.0.5"
        assert row["listen_port"] == 9443
        assert row["capabilities"]["interfaces"][0]["name"] == "eth0"
        assert row["approved_manifest"]["approved_ports"] == [443, 9090]
        # Explicit allowlist: exactly these keys, nothing secret-ish.
        assert set(row) == {
            "cn",
            "display_hostname",
            "status",
            "last_seen_at",
            "listen_addr",
            "listen_port",
            "capabilities",
            "approved_manifest",
        }

    def test_online_first_then_others_by_cn(self, client, db, user):
        cn_online = f"m-online-{uuid.uuid4().hex[:8]}"
        cn_unknown = f"a-unknown-{uuid.uuid4().hex[:8]}"
        cn_off_a = f"z-off-a-{uuid.uuid4().hex[:8]}"
        cn_off_b = f"z-off-b-{uuid.uuid4().hex[:8]}"
        _make_agent(db, cn_online)
        agent_registry.mark_online(db, cn_online)  # dialer's own liveness path
        _make_agent(db, cn_unknown, online=False)  # never connected -> unknown
        _make_agent(db, cn_off_a, online=False)
        agent_registry.mark_offline(db, cn_off_a)
        _make_agent(db, cn_off_b, online=False)
        agent_registry.mark_offline(db, cn_off_b)
        db.commit()
        _, token = user
        resp = client.get("/api/capture/agents", cookies=_auth_cookie(token))
        assert resp.status_code == 200
        rows = [
            a
            for a in resp.json()
            if a["cn"] in {cn_online, cn_unknown, cn_off_a, cn_off_b}
        ]
        assert [r["cn"] for r in rows] == [
            cn_online,  # online before everything else
            cn_unknown,  # non-online bucket sorted by CN
            cn_off_a,
            cn_off_b,
        ]
        online_row = rows[0]
        assert online_row["status"] == "online"
        assert online_row["last_seen_at"] is not None  # mark_online touched it

    def test_agent_without_capability_sheet_serializes_null(self, client, db, user):
        cn = _unique_cn()
        # registered, never hello'd (and never online: the pre-flight
        # would hard-block a mission to it)
        _make_agent(db, cn, capabilities=None, online=False)
        _, token = user
        resp = client.get("/api/capture/agents", cookies=_auth_cookie(token))
        assert resp.status_code == 200
        row = next(a for a in resp.json() if a["cn"] == cn)
        assert row["capabilities"] is None
        assert row["status"] == "unknown"


# ── Mission service (pure helpers) ─────────────────────────────────────


class _TaskStub:
    def __init__(self, state: str, stopped_by_user: bool = False):
        self.state = state
        self.stopped_by_user = stopped_by_user


class TestMissionServiceHelpers:
    def test_compute_mission_state_active_progression(self):
        assert mission_service.compute_mission_state([]) == "completed"
        assert mission_service.compute_mission_state([_TaskStub("pending")]) == "pending"
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("pending"), _TaskStub("pending")]
            )
            == "pending"
        )
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("pending"), _TaskStub("running")]
            )
            == "running"
        )
        assert mission_service.compute_mission_state([_TaskStub("starting")]) == "running"
        # "stopping" is an NV-internal state that keeps the mission active
        # (the agent has not confirmed the stop yet).
        assert mission_service.compute_mission_state([_TaskStub("stopping")]) == "running"
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("pending"), _TaskStub("stopping")]
            )
            == "running"
        )
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("stopping"), _TaskStub("completed")]
            )
            == "running"
        )

    def test_compute_mission_state_terminal_priority(self):
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("completed"), _TaskStub("stopped")]
            )
            == "stopped"
        )
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("completed"), _TaskStub("orphaned"), _TaskStub("stopped")]
            )
            == "orphaned"
        )
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("completed"), _TaskStub("failed"), _TaskStub("orphaned")]
            )
            == "failed"
        )
        assert mission_service.compute_mission_state([_TaskStub("completed")]) == "completed"

    def test_compute_mission_state_user_stopped_maps_to_completed(self):
        """A terminal "stopped" that confirmed a USER stop aggregates as
        "completed" (a finished capture); an agent-initiated "stopped"
        (no flag) keeps "stopped", and the worst outcome still wins."""
        user_stopped = _TaskStub("stopped", stopped_by_user=True)
        assert mission_service.compute_mission_state([user_stopped]) == "completed"
        assert (
            mission_service.compute_mission_state(
                [_TaskStub("completed"), user_stopped]
            )
            == "completed"
        )
        # Abnormal end (no user stop): unchanged.
        assert mission_service.compute_mission_state([_TaskStub("stopped")]) == "stopped"
        # Worse outcomes outrank the user-stop mapping.
        assert (
            mission_service.compute_mission_state(
                [user_stopped, _TaskStub("orphaned")]
            )
            == "orphaned"
        )
        assert (
            mission_service.compute_mission_state([user_stopped, _TaskStub("failed")])
            == "failed"
        )
        # An abnormal "stopped" is never hidden behind the mapping.
        assert (
            mission_service.compute_mission_state(
                [user_stopped, _TaskStub("stopped")]
            )
            == "stopped"
        )

    def test_stop_mission_rejects_terminal(self, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, _ = user
        mission = CaptureMission(
            owner_user_id=owner.id, reason="x", state="completed"
        )
        db.add(mission)
        db.flush()
        db.add(
            CaptureMissionTask(
                mission_id=mission.id, agent_cn=cn, filter_json={}, state="completed"
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as excinfo:
            mission_service.stop_mission(db, mission, owner)
        assert excinfo.value.status_code == 409
        assert excinfo.value.detail == "mission already completed"


# ── Dialer notify hooks (real dialer, slice 2) ─────────────────────────


class TestDialerNotifications:
    def test_notifications_swallow_unknown_missions(self):
        """The notify hooks never raise into the route: unknown ids
        resolve to zero dial targets, so this is a quiet no-op (the
        dialer thread it spins up is shut down again)."""
        try:
            notify_mission_created("missing-mission")
            notify_mission_stop("missing-mission")
        finally:
            dialer_module.reset_dialer()


# ── Signed mission offers (PROTOCOL.md §3) ────────────────────────────


class _FrozenDatetime(datetime):
    """datetime with a pinned now() so payload windows are reproducible."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)


class TestMissionProtocol:
    def test_envelope_signature_verifies_over_go_pinned_bytes(self, capture_env):
        """The envelope signs EXACTLY the Go-pinned canonical payload bytes."""
        canonical = capture_ca.canonical_mission_payload(GO_PINNED_PAYLOAD)
        assert canonical == GO_PINNED_CANONICAL.encode()

        envelope = mission_protocol.build_mission_envelope(GO_PINNED_PAYLOAD)
        assert envelope["type"] == "mission"
        assert envelope["key_id"].startswith("nv-ed25519-")
        assert len(envelope["key_id"]) == len("nv-ed25519-") + 12
        sig = base64.b64decode(envelope["sig"])
        assert len(sig) == 64
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            base64.b64decode(capture_ca.get_signing_public_key_base64())
        )
        pub.verify(sig, canonical)  # raises InvalidSignature on mismatch

    def test_envelope_is_deterministic(self, capture_env):
        first = mission_protocol.build_mission_envelope(GO_PINNED_PAYLOAD)
        second = mission_protocol.build_mission_envelope(GO_PINNED_PAYLOAD)
        assert first == second  # ed25519 is deterministic

    def test_envelope_tampered_payload_rejected(self, capture_env):
        envelope = mission_protocol.build_mission_envelope(GO_PINNED_PAYLOAD)
        tampered = dict(GO_PINNED_PAYLOAD, reason="tampered")
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            base64.b64decode(capture_ca.get_signing_public_key_base64())
        )
        with pytest.raises(InvalidSignature):
            pub.verify(
                base64.b64decode(envelope["sig"]),
                capture_ca.canonical_mission_payload(tampered),
            )

    def test_build_payload_shape_and_canonical_bytes(self, capture_env, monkeypatch):
        """Payload composes to pinned Go canonicalization with the v1
        deviations: window_start "" (start immediately) and issued_at ==
        build time."""
        monkeypatch.setattr(mission_protocol, "datetime", _FrozenDatetime)
        monkeypatch.setattr(settings, "capture_max_mission_bytes", 104857600)
        monkeypatch.setattr(settings, "capture_chunk_seconds", 5)

        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [9090, 443], "hosts": ["10.0.0.5"], "capture_all": False},
            mission_id="11111111-2222-3333-4444-555555555555",
            host="host-a",
            owner="alice",
            reason="investigate prometheus scrape path",
            interfaces=["eth0", "ens3"],
            duration_sec=300,
        )
        assert payload["window_start"] == ""  # start immediately (v1)
        assert payload["window_end"] == "2026-12-02T10:05:00Z"  # hard end
        assert payload["issued_at"] == "2026-12-02T10:00:00Z"
        assert payload["owner"] == "alice"  # username from the JWT
        assert payload["filter"]["ports"] == [443, 9090]  # sorted ascending
        # capture_all=False dropped (Go omitempty semantics).
        assert "capture_all" not in payload["filter"]

        expected = (
            '{"mission_id":"11111111-2222-3333-4444-555555555555","host":"host-a",'
            '"owner":"alice","reason":"investigate prometheus scrape path",'
            '"interfaces":["eth0","ens3"],"filter":{"proto":"tcp","ports":[443,9090],'
            '"hosts":["10.0.0.5"]},"window_start":"",'
            '"window_end":"2026-12-02T10:05:00Z","max_bytes":104857600,'
            '"chunk_seconds":5,"issued_at":"2026-12-02T10:00:00Z"}'
        )
        assert capture_ca.canonical_mission_payload(payload) == expected.encode()

    def test_build_payload_omitempty_and_nil_slices(self, capture_env, monkeypatch):
        monkeypatch.setattr(mission_protocol, "datetime", _FrozenDatetime)
        payload = mission_protocol.build_mission_payload(
            {"proto": "any", "ports": None, "hosts": None, "capture_all": False},
            mission_id="m",
            host="host-a",
            owner="alice",
            reason="r",
            interfaces=None,
            duration_sec=60,
        )
        assert payload["interfaces"] is None  # Go nil slice -> canonical null
        canonical = capture_ca.canonical_mission_payload(payload)
        assert b'"interfaces":null' in canonical  # key always present
        # v1.14.3: capture_all is DERIVED from empty ports — the wire
        # filter always carries it so the agent's manifest gate applies.
        assert payload["filter"] == {"proto": "any", "capture_all": True}
        assert b'"filter":{"proto":"any","capture_all":true}' in canonical

    def test_build_payload_max_bytes_splits_mission_budget(
        self, capture_env, monkeypatch
    ):
        """Per-host max_bytes = min(per-agent cap, total budget //
        host_count) — issue #29, frozen decision #7. Defaults: 10 hosts
        get 30 MiB each out of the 300 MiB budget; a single host keeps
        the historical per-agent cap (host_count defaults to 1)."""
        monkeypatch.setattr(settings, "capture_max_mission_bytes", 100 * 1024 * 1024)
        monkeypatch.setattr(
            settings, "capture_max_mission_bytes_total", 300 * 1024 * 1024
        )
        kwargs = dict(
            mission_id="m",
            host="host-a",
            owner="alice",
            reason="r",
            interfaces=["eth0"],
            duration_sec=60,
        )
        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [443], "capture_all": False},
            host_count=10,
            **kwargs,
        )
        # 10 hosts -> 30 MiB each (the spec's example with defaults).
        assert payload["max_bytes"] == 30 * 1024 * 1024
        # Single host: the per-agent cap is the min() and stays the
        # historical value.
        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [443], "capture_all": False},
            **kwargs,
        )
        assert payload["max_bytes"] == 100 * 1024 * 1024
        # The per-agent cap remains the CEILING: a budget slice above it
        # (2 hosts x 150 MiB) is clamped back to 100 MiB.
        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [443], "capture_all": False},
            host_count=2,
            **kwargs,
        )
        assert payload["max_bytes"] == 100 * 1024 * 1024
        # A total budget BELOW the per-agent cap wins the min().
        monkeypatch.setattr(
            settings, "capture_max_mission_bytes_total", 50 * 1024 * 1024
        )
        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [443], "capture_all": False},
            **kwargs,
        )
        assert payload["max_bytes"] == 50 * 1024 * 1024

    def test_build_payload_null_interfaces_with_ports(self, capture_env, monkeypatch):
        """interfaces null + explicit ports: interfaces stays null (all
        approved, agent-resolved) and NO capture_all is derived."""
        monkeypatch.setattr(mission_protocol, "datetime", _FrozenDatetime)
        payload = mission_protocol.build_mission_payload(
            {"proto": "tcp", "ports": [443], "hosts": None, "capture_all": False},
            mission_id="m",
            host="host-a",
            owner="alice",
            reason="r",
            interfaces=None,
            duration_sec=60,
        )
        assert payload["interfaces"] is None
        assert payload["filter"] == {"proto": "tcp", "ports": [443]}
        canonical = capture_ca.canonical_mission_payload(payload)
        assert b'"interfaces":null' in canonical
        assert b"capture_all" not in canonical

    def test_rfc3339_utc(self):
        assert (
            mission_protocol.rfc3339_utc(datetime(2026, 12, 2, 10, 0, 5, tzinfo=UTC))
            == "2026-12-02T10:00:05Z"
        )
        # Aware non-UTC input is converted to UTC at second precision.
        plus_one = datetime(2026, 12, 2, 11, 0, 5, tzinfo=timezone(timedelta(hours=1)))
        assert mission_protocol.rfc3339_utc(plus_one) == "2026-12-02T10:00:05Z"
