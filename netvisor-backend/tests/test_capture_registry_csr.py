"""Agent registry + CSR endpoint (Branch 2 slice 1)."""

import uuid

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from src.config import settings
from src.db.models import CaptureAgent, CaptureAudit
from src.services import agent_registry, capture_audit
from src.services.capture_ca import reset_capture_ca_cache

DEPLOY_TOKEN = "test-deploy-token"


@pytest.fixture()
def capture_env(tmp_path, monkeypatch):
    """Isolated capture material + cold CA caches for one test."""
    ca_dir = tmp_path / "capture-ca"
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_cert", None)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    reset_capture_ca_cache()
    yield ca_dir
    reset_capture_ca_cache()


@pytest.fixture()
def deploy_token(monkeypatch):
    monkeypatch.setattr(settings, "capture_deploy_token", DEPLOY_TOKEN)
    return DEPLOY_TOKEN


def _make_csr_pem(cn: str | None = "worker-01") -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = (
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        if cn
        else x509.Name([])
    )
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(name)
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode()


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _unique_cn(prefix: str = "worker") -> str:
    """Unique agent CN per test.

    The test DB is shared across all tests in an xdist worker process and
    route commits PERSIST (the db fixture rollback can't undo them), so
    fixed identities like "worker-01" would collide across tests.
    """
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _csr_body(cn: str | None = "worker-01", **extra) -> dict:
    body = {"csr_pem": _make_csr_pem(cn)}
    body.update(extra)
    return body


# ── CSR endpoint ───────────────────────────────────────────────────────


class TestCsrEndpoint:
    def test_issues_certificate_with_token(self, client, capture_env, deploy_token, db):
        cn = _unique_cn()
        resp = client.post(
            "/api/agents/csr",
            json=_csr_body(cn, listen_addr="10.0.0.5", listen_port=9443),
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 200
        cert = x509.load_pem_x509_certificate(resp.json()["cert_pem"].encode())
        cert_cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        assert cert_cn == cn

        # Registry row upserted with the declared listen endpoint.
        agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).one()
        assert agent.status == "unknown"  # never connected yet
        assert agent.listen_addr == "10.0.0.5"
        assert agent.listen_port == 9443

        # Audit row appended.
        audit = db.query(CaptureAudit).filter_by(action="agent_issued", agent_cn=cn).one()
        assert audit.detail["listen_port"] == 9443

    def test_403_without_token(self, client, capture_env, deploy_token):
        resp = client.post("/api/agents/csr", json=_csr_body())
        assert resp.status_code == 403

    def test_403_with_wrong_token(self, client, capture_env, deploy_token):
        resp = client.post(
            "/api/agents/csr", json=_csr_body(), headers=_auth("wrong-token")
        )
        assert resp.status_code == 403

    def test_403_with_malformed_auth_header(self, client, capture_env, deploy_token):
        resp = client.post(
            "/api/agents/csr",
            json=_csr_body(),
            headers={"Authorization": f"Token {DEPLOY_TOKEN}"},
        )
        assert resp.status_code == 403

    def test_403_when_deploy_token_unset(self, client, capture_env, monkeypatch):
        """Unset token = endpoint disabled, even with any bearer value."""
        monkeypatch.setattr(settings, "capture_deploy_token", "")
        resp = client.post(
            "/api/agents/csr", json=_csr_body(), headers=_auth("anything")
        )
        assert resp.status_code == 403

    def test_400_garbage_csr(self, client, capture_env, deploy_token):
        resp = client.post(
            "/api/agents/csr",
            json={"csr_pem": "definitely not a PEM CSR"},
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 400

    def test_422_missing_cn(self, client, capture_env, deploy_token):
        resp = client.post(
            "/api/agents/csr",
            json=_csr_body(cn=None),
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 422

    def test_token_never_logged(self, client, capture_env, deploy_token, caplog):
        with caplog.at_level("WARNING", logger="netvisor.capture"):
            client.post(
                "/api/agents/csr", json=_csr_body(), headers=_auth(DEPLOY_TOKEN + "-x")
            )
        messages = " | ".join(r.getMessage() for r in caplog.records)
        assert DEPLOY_TOKEN not in messages
        assert DEPLOY_TOKEN + "-x" not in messages
        assert "invalid deploy token" in messages

    def test_reissue_upserts_single_agent_row(
        self, client, capture_env, deploy_token, db
    ):
        cn = _unique_cn()
        for _ in range(2):
            resp = client.post(
                "/api/agents/csr", json=_csr_body(cn), headers=_auth(DEPLOY_TOKEN)
            )
            assert resp.status_code == 200
        assert db.query(CaptureAgent).filter(CaptureAgent.cn == cn).count() == 1
        assert db.query(CaptureAudit).filter_by(action="agent_issued", agent_cn=cn).count() == 2


# ── Agent registry service ─────────────────────────────────────────────


class TestAgentRegistry:
    def test_upsert_creates_then_updates(self, db):
        cn = _unique_cn()
        agent = agent_registry.upsert_agent(
            db, cn, listen_addr="10.0.0.5", listen_port=9443
        )
        db.commit()
        assert agent.cn == cn
        assert agent.status == "unknown"
        assert agent.listen_addr == "10.0.0.5"

        agent_registry.upsert_agent(db, cn, listen_addr="10.0.0.6")
        db.commit()
        rows = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).all()
        assert len(rows) == 1
        assert rows[0].listen_addr == "10.0.0.6"
        assert rows[0].listen_port == 9443  # untouched by the second upsert

    def test_capability_sheet_and_status_lifecycle(self, db):
        cn = _unique_cn()
        sheet = {
            "protocol": 1,
            "agent_id": cn,
            "generated_at": "2026-12-04T10:00:00Z",
            "interfaces": [
                {"name": "eth0", "ifindex": 2, "mtu": 1500, "ips": ["10.0.0.5"]}
            ],
            "listeners": [{"proto": "tcp", "port": 443}],
        }
        agent_registry.upsert_agent(db, cn)
        agent = agent_registry.set_capability_sheet(db, cn, sheet)
        db.commit()
        assert agent.capabilities == sheet
        assert agent.last_seen_at is not None  # hello proves liveness
        assert agent.status == "unknown"  # mark_online owns status

        online = agent_registry.mark_online(db, cn)
        db.commit()
        assert online.status == "online"

        gone = agent_registry.mark_offline(db, cn)
        db.commit()
        assert gone.status == "offline"
        assert gone.last_seen_at is not None  # last KNOWN contact preserved

    def test_hello_hostname_stored_and_never_clobbered(self, db):
        cn = _unique_cn()
        agent_registry.upsert_agent(db, cn)
        # Non-empty hello hostname is stripped and stored (issue #39).
        agent = agent_registry.set_capability_sheet(db, cn, {}, hostname="  worker-01.lab  ")
        db.commit()
        assert agent.display_hostname == "worker-01.lab"
        # Missing / blank hostname (old agent) keeps the stored value.
        agent_registry.set_capability_sheet(db, cn, {})
        agent_registry.set_capability_sheet(db, cn, {}, hostname="   ")
        agent_registry.set_capability_sheet(db, cn, {}, hostname="")
        db.commit()
        assert agent_registry.get_agent(db, cn).display_hostname == "worker-01.lab"
        # A later non-empty value updates it; the length is capped.
        agent_registry.set_capability_sheet(db, cn, {}, hostname="renamed-host")
        db.commit()
        assert agent_registry.get_agent(db, cn).display_hostname == "renamed-host"
        agent_registry.set_capability_sheet(db, cn, {}, hostname="x" * 400)
        db.commit()
        assert len(agent_registry.get_agent(db, cn).display_hostname) == 255

    def test_refresh_last_seen_touches_timestamp_only(self, db):
        cn = _unique_cn()
        agent_registry.upsert_agent(db, cn)
        agent_registry.mark_offline(db, cn)
        db.commit()
        refreshed = agent_registry.refresh_last_seen(db, cn)
        db.commit()
        assert refreshed.status == "offline"
        assert refreshed.last_seen_at is not None

    def test_unknown_cn_returns_none(self, db):
        ghost = _unique_cn("ghost")
        assert agent_registry.get_agent(db, ghost) is None
        assert agent_registry.set_capability_sheet(db, ghost, {}) is None
        assert agent_registry.mark_online(db, ghost) is None
        assert agent_registry.mark_offline(db, ghost) is None


# ── Audit (append-only) ────────────────────────────────────────────────


class TestCaptureAudit:
    def test_record_audit_fields_roundtrip(self, db):
        row = capture_audit.record_audit(
            db,
            "agent_issued",
            actor_user_id=None,
            agent_cn="worker-01",
            detail={"listen_port": 9443},
        )
        db.commit()
        stored = db.query(CaptureAudit).filter_by(id=row.id).one()
        assert stored.action == "agent_issued"
        assert stored.agent_cn == "worker-01"
        assert stored.actor_user_id is None  # machine event
        assert stored.mission_id is None
        assert stored.detail == {"listen_port": 9443}
        assert stored.ts is not None

    def test_audit_rows_survive_agent_deletion(self, db, client, capture_env, deploy_token):
        """Audit rows carry plain-string references (no FK) on purpose."""
        cn = _unique_cn()
        resp = client.post(
            "/api/agents/csr", json=_csr_body(cn), headers=_auth(DEPLOY_TOKEN)
        )
        assert resp.status_code == 200
        db.query(CaptureAgent).filter(CaptureAgent.cn == cn).delete()
        db.commit()
        assert db.query(CaptureAudit).filter_by(agent_cn=cn).count() == 1
