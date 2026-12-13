"""Manifest approval endpoint (issue #14): PUT /api/capture/agents/{cn}/manifest.

CaptureAgent.approved_manifest was read by mission validation
(mission_service._validate_task) and served by the agents list endpoint,
but nothing in the backend ever wrote it — a fresh agent could only
become capture-ready via a manual DB edit (the corporate POC hit this on
every new agent). These tests pin the endpoint that closes that gap:
request validation mirroring the agent's own allowlist loader, the
upsert + manifest_approved audit row, and the integration with mission
validation (approved ports now pass, unapproved ports still refuse).
"""

import uuid

from src.config import settings
from src.db.models import CaptureAudit
from src.services import agent_registry


def _unique_cn(prefix: str = "worker") -> str:
    """Unique agent CN per test.

    The test DB is shared across all tests in an xdist worker process and
    route commits PERSIST (the db fixture rollback can't undo them), so
    fixed identities like "worker-01" would collide across tests.
    """
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _auth_cookie(token: str) -> dict:
    """JWT auth cookie (same audience as the agents/mission endpoints)."""
    return {"access_token": token}


def _make_agent(db, cn: str):
    """Fresh agent row exactly as CSR issuance leaves it: listen endpoint
    known (mission validation requires one), NO manifest yet, never
    connected."""
    agent_registry.upsert_agent(db, cn, listen_addr="10.0.0.5", listen_port=9443)
    agent = agent_registry.get_agent(db, cn)
    assert agent.approved_manifest is None
    db.commit()
    return agent


# Unsorted on purpose: the endpoint stores both lists sorted canonically
# (mirrors the agent's own allowlist loader).
MANIFEST_BODY = {
    "approved_ports": [9090, 443],
    "approved_interfaces": ["ens3", "eth0"],
    "notes": "corporate POC host",
}


def _put_manifest(client, token: str, cn: str, body: dict):
    return client.put(
        f"/api/capture/agents/{cn}/manifest",
        json=body,
        cookies=_auth_cookie(token),
    )


def _mission_body(cn: str, *, ports=None, interfaces=None) -> dict:
    """Create-mission body with one task; ports=None derives capture_all
    (v1.14.3) which the manifest's allow_unfiltered_capture must gate."""
    flt = {"proto": "tcp", "ports": ports, "hosts": None, "capture_all": False}
    task = {"agent_cn": cn, "filter": flt}
    if interfaces is not None:
        task["interfaces"] = interfaces
    return {"reason": "investigate prometheus scrape path", "tasks": [task]}


class TestManifestApprovalEndpoint:
    def test_401_without_auth_cookie(self, client):
        resp = client.put(
            f"/api/capture/agents/{_unique_cn()}/manifest",
            json=dict(MANIFEST_BODY),
        )
        assert resp.status_code == 401

    def test_404_unknown_agent(self, client, db, user):
        cn = _unique_cn()
        _, token = user
        resp = _put_manifest(client, token, cn, dict(MANIFEST_BODY))
        assert resp.status_code == 404
        # Nothing audited for a CN that does not exist.
        assert (
            db.query(CaptureAudit)
            .filter_by(action="manifest_approved", agent_cn=cn)
            .count()
            == 0
        )

    def test_happy_path_approves_and_unblocks_missions(
        self, client, db, user, monkeypatch
    ):
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user

        # The motivating bug: BEFORE approval, mission validation refuses
        # (the pre-flight reason list carries the per-host reason, issue
        # #16; the manifest check fires before the online check).
        before = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=[443]),
            cookies=_auth_cookie(token),
        )
        assert before.status_code == 400
        assert "has no approved manifest" in before.json()["detail"][0]["reason"]

        resp = _put_manifest(client, token, cn, dict(MANIFEST_BODY))
        assert resp.status_code == 200
        data = resp.json()
        # Same shape the agents list endpoint serves (no new keys).
        assert set(data) == {
            "cn",
            "display_hostname",
            "status",
            "last_seen_at",
            "listen_addr",
            "listen_port",
            "capabilities",
            "approved_manifest",
        }
        assert data["cn"] == cn
        assert data["status"] == "unknown"  # approval is not a connection
        assert data["listen_addr"] == "10.0.0.5"  # untouched by the approval
        manifest = data["approved_manifest"]
        assert manifest["approved_ports"] == [443, 9090]  # sorted canonically
        assert manifest["approved_interfaces"] == ["ens3", "eth0"]  # sorted
        assert manifest["allow_unfiltered_capture"] is False  # always, by design
        assert manifest["notes"] == "corporate POC host"

        # The agents list endpoint serves exactly the stored manifest.
        listed = next(
            a
            for a in client.get(
                "/api/capture/agents", cookies=_auth_cookie(token)
            ).json()
            if a["cn"] == cn
        )
        assert listed["approved_manifest"] == manifest

        # Mission validation now passes for a task whose ports are
        # approved. The create-time pre-flight (issue #16) also requires
        # the agent to be ONLINE — approval is not a connection, so the
        # agent's first connection is simulated here (the hello/probe
        # path marks it online in production).
        agent_registry.mark_online(db, cn)
        db.commit()
        created = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=[443]),
            cookies=_auth_cookie(token),
        )
        assert created.status_code == 201
        assert created.json()["tasks"][0]["filter_json"]["ports"] == [443]

    def test_unapproved_port_still_refused_by_mission_validation(
        self, client, db, user, monkeypatch
    ):
        """The negative case that motivated the issue: approval is an
        allowlist, not a blanket green light."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = _put_manifest(
            client,
            token,
            cn,
            {"approved_ports": [443], "approved_interfaces": ["eth0"]},
        )
        assert resp.status_code == 200
        refused = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=[9999]),
            cookies=_auth_cookie(token),
        )
        assert refused.status_code == 400
        assert refused.json()["detail"] == [
            {"agent_cn": cn, "reason": f"port 9999 not approved for agent {cn}"}
        ]

    def test_unfiltered_capture_still_refused_after_approval(
        self, client, db, user, monkeypatch
    ):
        """The endpoint always stores allow_unfiltered_capture=False —
        approving ports/interfaces must never silently open capture-all."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = _put_manifest(
            client,
            token,
            cn,
            {"approved_ports": [443], "approved_interfaces": ["eth0"]},
        )
        assert resp.status_code == 200
        refused = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=None),  # empty ports = capture_all
            cookies=_auth_cookie(token),
        )
        assert refused.status_code == 400
        assert refused.json()["detail"] == [
            {
                "agent_cn": cn,
                "reason": f"unfiltered capture not allowed for agent {cn}",
            }
        ]

    def test_audit_row_records_approver_and_manifest(self, client, db, user):
        cn = _unique_cn()
        _make_agent(db, cn)
        owner, token = user
        resp = _put_manifest(client, token, cn, dict(MANIFEST_BODY))
        assert resp.status_code == 200
        audit = (
            db.query(CaptureAudit)
            .filter_by(action="manifest_approved", agent_cn=cn)
            .one()
        )
        assert audit.actor_user_id == owner.id
        assert audit.detail["approved_by"] == owner.username
        assert audit.detail["approved_manifest"]["approved_ports"] == [443, 9090]
        assert audit.detail["approved_manifest"]["approved_interfaces"] == [
            "ens3",
            "eth0",
        ]

    def test_reapproval_replaces_whole_manifest(self, client, db, user):
        """Full upsert: the new body replaces the stored object — no stale
        keys (notes/ports from the previous approval) survive."""
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        first = _put_manifest(client, token, cn, dict(MANIFEST_BODY))
        assert first.status_code == 200
        second = _put_manifest(
            client,
            token,
            cn,
            {"approved_ports": [22], "approved_interfaces": []},
        )
        assert second.status_code == 200
        manifest = second.json()["approved_manifest"]
        assert manifest["approved_ports"] == [22]
        assert manifest["approved_interfaces"] == []
        assert manifest["allow_unfiltered_capture"] is False
        assert "notes" not in manifest
        assert (
            db.query(CaptureAudit)
            .filter_by(action="manifest_approved", agent_cn=cn)
            .count()
            == 2
        )

    def test_string_ports_are_coerced_to_ints(
        self, client, db, user, monkeypatch
    ):
        """Mission validation compares the task filter's INT ports by plain
        membership; the schema coerces "443" to 443 so a string-y client
        cannot store a manifest that silently never matches."""
        monkeypatch.setattr(settings, "capture_max_mission_duration_sec", 900)
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = _put_manifest(
            client,
            token,
            cn,
            {"approved_ports": ["443"], "approved_interfaces": ["eth0"]},
        )
        assert resp.status_code == 200
        stored = resp.json()["approved_manifest"]["approved_ports"]
        assert stored == [443]
        assert all(isinstance(port, int) for port in stored)
        # The pre-flight's online requirement (issue #16): the agent's
        # first connection is simulated before the mission create.
        agent_registry.mark_online(db, cn)
        db.commit()
        created = client.post(
            "/api/capture/missions",
            json=_mission_body(cn, ports=[443]),
            cookies=_auth_cookie(token),
        )
        assert created.status_code == 201


class TestManifestRequestBodyValidation:
    """Invalid bodies answer 422 (FastAPI request validation, pydantic) —
    mirrors the CSR endpoint's schema-driven error convention."""

    def _assert_422(self, client, db, user, body):
        cn = _unique_cn()
        _make_agent(db, cn)
        _, token = user
        resp = _put_manifest(client, token, cn, body)
        assert resp.status_code == 422, resp.text
        # A rejected body must not touch the agent's (absent) manifest.
        agent = agent_registry.get_agent(db, cn)
        db.refresh(agent)
        assert agent.approved_manifest is None
        return resp

    def test_port_zero(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": [0], "approved_interfaces": []}
        )

    def test_port_over_65535(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": [70000], "approved_interfaces": []}
        )

    def test_duplicate_port(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": [443, 443], "approved_interfaces": []}
        )

    def test_empty_interface_name(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": [], "approved_interfaces": [""]}
        )

    def test_whitespace_only_interface_name(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": [], "approved_interfaces": ["   "]}
        )

    def test_duplicate_interface(self, client, db, user):
        self._assert_422(
            client,
            db,
            user,
            {"approved_ports": [], "approved_interfaces": ["eth0", "eth0"]},
        )

    def test_notes_over_cap(self, client, db, user):
        self._assert_422(
            client,
            db,
            user,
            {"approved_ports": [], "approved_interfaces": [], "notes": "x" * 501},
        )

    def test_ports_not_a_list(self, client, db, user):
        self._assert_422(
            client, db, user, {"approved_ports": "443", "approved_interfaces": []}
        )

    def test_allow_unfiltered_capture_not_acceptable(self, client, db, user):
        """extra="forbid": the approval API deliberately does not accept
        allow_unfiltered_capture — granting it must fail loudly, never
        silently."""
        self._assert_422(
            client,
            db,
            user,
            {
                "approved_ports": [443],
                "approved_interfaces": [],
                "allow_unfiltered_capture": True,
            },
        )
