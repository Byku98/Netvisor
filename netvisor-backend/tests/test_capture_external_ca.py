"""External-CA mode (issue #36): CSR pending queue + dialer cert via config.

AUTO-CA (default) must stay byte-identical to the legacy behavior —
immediate issuance from the capture CA. EXTERNAL-CA mode reroutes the
machine-facing CSR endpoint into a PENDING queue the operator signs
with their OWN PKI/HSM and delivers back; NV NEVER touches the CA
private key (structurally: it refuses NETVISOR_CAPTURE_CA_KEY in this
mode) and the dialer client certificate must be PROVIDED via config
(not auto-issued).

The loopback suite drives REAL TLS with operator-signed material: the
operator PKI certificate anchors the FakeAgent, NV dials with the
PROVIDED dialer pair, and the handshake only completes because both
sides verify against the operator certificate — while NV generates no
CA key and auto-issues no dialer cert.
"""

import datetime
import time
import uuid
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from test_capture_dialer import FakeAgent

from src.config import settings
from src.db.models import CaptureAgent, CaptureAudit, CaptureCsrRequest
from src.services import agent_registry, capture_ca
from src.services.capture_ca import CaptureCAError, reset_capture_ca_cache

DEPLOY_TOKEN = "test-deploy-token"


# ── Operator PKI helpers (the operator's OWN signing stack) ────────────


def _operator_ca(directory: Path) -> tuple[Path, Path, x509.Certificate]:
    """A self-signed operator CA (the operator's PKI stand-in)."""
    directory.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Operator Test PKI")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "operator-ca.crt"
    key_path = directory / "operator-ca.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path, cert


def _operator_cert_pem(
    issuer_cert: x509.Certificate,
    issuer_key,
    csr: x509.CertificateSigningRequest,
) -> str:
    """Sign a CSR with the operator PKI using the agent mTLS profile
    (the same profile sign_csr() uses in auto-CA mode)."""
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(issuer_cert.subject)
        .public_key(csr.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]
            ),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _write_dialer_pair(
    directory: Path, operator_cert: x509.Certificate, operator_key
) -> tuple[Path, Path]:
    """NV's dialer client cert/key pair, signed by the operator PKI."""
    directory.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, capture_ca.NV_CLIENT_CN)])
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "dialer.crt"
    key_path = directory / "dialer.key"
    cert_path.write_text(_operator_cert_pem(operator_cert, operator_key, csr), encoding="ascii")
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _make_csr_pem(cn: str = "worker-01") -> str:
    return _make_csr(cn).public_bytes(serialization.Encoding.PEM).decode()


def _make_csr(cn: str = "worker-01") -> x509.CertificateSigningRequest:
    key = ec.generate_private_key(ec.SECP256R1())
    return (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .sign(key, hashes.SHA256())
    )


def _load_operator(directory: Path) -> tuple[x509.Certificate, object]:
    cert_path = directory / "operator-ca.crt"
    key_path = directory / "operator-ca.key"
    return (
        x509.load_pem_x509_certificate(cert_path.read_bytes()),
        serialization.load_pem_private_key(key_path.read_bytes(), password=None),
    )


def _unique_cn(prefix: str = "worker") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _cookie(token: str) -> dict:
    return {"access_token": token}


def wait_until(predicate, timeout=15.0, interval=0.2, message="condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(f"{message} within {timeout}s")


@pytest.fixture()
def external_env(tmp_path, monkeypatch):
    """External-CA mode with an isolated operator PKI + cold caches."""
    ca_dir = tmp_path / "capture-ca"
    op_cert_path, _, _ = _operator_ca(tmp_path / "op")
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_mode", "external")
    monkeypatch.setattr(settings, "capture_ca_cert", op_cert_path)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_dialer_cert", None)
    monkeypatch.setattr(settings, "capture_dialer_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    reset_capture_ca_cache()
    yield ca_dir
    reset_capture_ca_cache()


@pytest.fixture()
def deploy_token(monkeypatch):
    monkeypatch.setattr(settings, "capture_deploy_token", DEPLOY_TOKEN)
    return DEPLOY_TOKEN


# ── Machine-facing CSR endpoint (external-CA branch) ───────────────────


class TestExternalCsrEndpoint:
    def test_first_csr_is_queued_pending(self, client, external_env, deploy_token, db):
        cn = _unique_cn()
        resp = client.post(
            "/api/agents/csr",
            json={
                "csr_pem": _make_csr_pem(cn),
                "listen_addr": "10.0.0.5",
                "listen_port": 9443,
            },
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 202
        assert resp.json() == {"pending": True, "cn": cn}

        row = db.query(CaptureCsrRequest).filter(CaptureCsrRequest.cn == cn).one()
        assert row.status == "pending"
        assert row.cert_pem is None
        assert row.listen_addr == "10.0.0.5"
        assert row.listen_port == 9443

        # No agent registry row yet — only the queue row exists.
        assert db.query(CaptureAgent).filter(CaptureAgent.cn == cn).count() == 0
        audit = (
            db.query(CaptureAudit).filter_by(action="agent_csr_pending", agent_cn=cn).one()
        )
        assert audit.detail["listen_port"] == 9443
        assert (
            db.query(CaptureAudit).filter_by(action="agent_issued", agent_cn=cn).count()
            == 0
        )

    def test_no_ca_key_material_is_created(self, client, external_env, deploy_token):
        """INVARIANT: external-CA mode never generates (or accepts) the
        CA private key — no auto-generated CA, no auto-issued dialer
        cert."""
        cn = _unique_cn()
        resp = client.post(
            "/api/agents/csr",
            json={"csr_pem": _make_csr_pem(cn)},
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 202
        assert not (external_env / "capture-ca.key").exists()
        assert not (external_env / "capture-ca.crt").exists()
        assert not (external_env / "nv-mission-client.crt").exists()
        assert not (external_env / "nv-mission-client.key").exists()
        # The dialer cert holder refuses to auto-issue as well.
        with pytest.raises(CaptureCAError):
            capture_ca.ensure_nv_client_cert()

    def test_operator_delivery_then_agent_retry_receives_cert(
        self, client, external_env, deploy_token, db, user
    ):
        cn = _unique_cn()
        csr_pem = _make_csr_pem(cn)
        first = client.post(
            "/api/agents/csr", json={"csr_pem": csr_pem}, headers=_auth(DEPLOY_TOKEN)
        )
        assert first.status_code == 202

        # Operator lists the queue (JWT), signs the CSR externally.
        queue = client.get("/api/capture/agents/pending-csrs", cookies=_cookie(user[1]))
        assert queue.status_code == 200
        rows = [row for row in queue.json() if row["cn"] == cn]
        assert len(rows) == 1
        assert rows[0]["status"] == "pending"
        assert rows[0]["csr_pem"] == csr_pem

        operator_cert, operator_key = _load_operator(
            Path(str(external_env)).parent / "op"
        )
        csr = x509.load_pem_x509_csr(csr_pem.encode())
        cert_pem = _operator_cert_pem(operator_cert, operator_key, csr)
        delivered = client.put(
            f"/api/capture/agents/{cn}/certificate",
            json={"cert_pem": cert_pem},
            cookies=_cookie(user[1]),
        )
        assert delivered.status_code == 200
        assert delivered.json()["status"] == "delivered"
        assert delivered.json()["cert_pem"] == cert_pem

        # The agent retries the IDENTICAL CSR and receives the cert.
        retry = client.post(
            "/api/agents/csr", json={"csr_pem": csr_pem}, headers=_auth(DEPLOY_TOKEN)
        )
        assert retry.status_code == 200
        assert retry.json()["cert_pem"] == cert_pem

        # Registry upsert + audit parity with the auto-CA issuance.
        agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).one()
        assert agent.status == "unknown"
        issued = (
            db.query(CaptureAudit).filter_by(action="agent_issued", agent_cn=cn).one()
        )
        assert issued.detail["mode"] == "external"
        assert "Operator Test PKI" in issued.detail["issuer"]
        delivered_audits = (
            db.query(CaptureAudit)
            .filter_by(action="agent_cert_delivered", agent_cn=cn)
            .all()
        )
        assert len(delivered_audits) == 1
        assert delivered_audits[0].actor_user_id == user[0].id

    def test_different_key_on_delivered_row_conflicts(
        self, client, external_env, deploy_token, user
    ):
        cn = _unique_cn()
        csr_pem = _make_csr_pem(cn)
        client.post(
            "/api/agents/csr", json={"csr_pem": csr_pem}, headers=_auth(DEPLOY_TOKEN)
        )
        operator_cert, operator_key = _load_operator(
            Path(str(external_env)).parent / "op"
        )
        # The operator signs THE QUEUED CSR (retrieved via the list endpoint).
        queued = client.get(
            "/api/capture/agents/pending-csrs?status=pending", cookies=_cookie(user[1])
        )
        queued_pem = [r for r in queued.json() if r["cn"] == cn][0]["csr_pem"]
        cert_pem = _operator_cert_pem(
            operator_cert,
            operator_key,
            x509.load_pem_x509_csr(queued_pem.encode()),
        )
        delivered = client.put(
            f"/api/capture/agents/{cn}/certificate",
            json={"cert_pem": cert_pem},
            cookies=_cookie(user[1]),
        )
        assert delivered.status_code == 200

        # A retry presenting a DIFFERENT public key never receives the
        # delivered certificate.
        other = client.post(
            "/api/agents/csr",
            json={"csr_pem": _make_csr_pem(cn)},
            headers=_auth(DEPLOY_TOKEN),
        )
        assert other.status_code == 409

    def test_deliver_rejects_garbage_other_cn_and_wrong_key(
        self, client, external_env, deploy_token, user
    ):
        cn = _unique_cn()
        csr_pem = _make_csr_pem(cn)
        csr_resp = client.post(
            "/api/agents/csr", json={"csr_pem": csr_pem}, headers=_auth(DEPLOY_TOKEN)
        )
        assert csr_resp.status_code == 202
        operator_cert, operator_key = _load_operator(
            Path(str(external_env)).parent / "op"
        )
        headers = _cookie(user[1])

        garbage = client.put(
            f"/api/capture/agents/{cn}/certificate",
            json={"cert_pem": "definitely not PEM"},
            cookies=headers,
        )
        assert garbage.status_code == 400

        other_cn_cert = _operator_cert_pem(
            operator_cert, operator_key, _make_csr(_unique_cn())
        )
        wrong_cn = client.put(
            f"/api/capture/agents/{cn}/certificate",
            json={"cert_pem": other_cn_cert},
            cookies=headers,
        )
        assert wrong_cn.status_code == 400
        assert "does not match" in wrong_cn.json()["detail"]

        # Same subject CN, DIFFERENT key pair (the operator signed
        # another CSR): never accepted for this request.
        same_cn_other_key = _operator_cert_pem(operator_cert, operator_key, _make_csr(cn))
        wrong_key = client.put(
            f"/api/capture/agents/{cn}/certificate",
            json={"cert_pem": same_cn_other_key},
            cookies=headers,
        )
        assert wrong_key.status_code == 400
        assert "public key does not match" in wrong_key.json()["detail"]

    def test_deliver_404_unknown_cn(self, client, external_env, user):
        resp = client.put(
            f"/api/capture/agents/{_unique_cn()}/certificate",
            json={"cert_pem": "-----BEGIN CERTIFICATE-----"},
            cookies=_cookie(user[1]),
        )
        assert resp.status_code == 404

    def test_operator_endpoints_require_jwt(self, client, external_env, deploy_token):
        cn = _unique_cn()
        client.post(
            "/api/agents/csr",
            json={"csr_pem": _make_csr_pem(cn)},
            headers=_auth(DEPLOY_TOKEN),
        )
        listed = client.get("/api/capture/agents/pending-csrs")
        assert listed.status_code == 401
        delivered = client.put(
            f"/api/capture/agents/{cn}/certificate", json={"cert_pem": "x"}
        )
        assert delivered.status_code == 401

    def test_queue_untouched_in_auto_mode(
        self, client, external_env, deploy_token, monkeypatch, db
    ):
        """Default (mode auto / unset) is byte-identical legacy behavior:
        immediate issuance, empty queue."""
        monkeypatch.setattr(settings, "capture_ca_mode", "auto")
        monkeypatch.setattr(settings, "capture_ca_cert", None)
        monkeypatch.setattr(settings, "capture_ca_key", None)
        reset_capture_ca_cache()
        cn = _unique_cn()
        resp = client.post(
            "/api/agents/csr",
            json={"csr_pem": _make_csr_pem(cn)},
            headers=_auth(DEPLOY_TOKEN),
        )
        assert resp.status_code == 200
        assert "cert_pem" in resp.json()
        assert db.query(CaptureCsrRequest).filter(CaptureCsrRequest.cn == cn).count() == 0


# ── External-CA material invariants (config validation) ────────────────


class TestExternalCaMaterial:
    def test_startup_config_validation(self, external_env, tmp_path, monkeypatch):
        """The startup-level validator reports every external-CA config
        problem without raising or reading material (the lazy path stays
        the hard gate)."""
        # Baseline external-CA fixture state: only the dialer pair missing.
        problems = capture_ca.validate_external_ca_config()
        assert len(problems) == 1
        assert "DIALER" in problems[0]
        # A configured CA key is reported as forbidden (the invariant).
        monkeypatch.setattr(settings, "capture_ca_key", tmp_path / "ca.key")
        assert any("CA_KEY" in p for p in capture_ca.validate_external_ca_config())
        # AUTO mode: nothing to validate.
        monkeypatch.setattr(settings, "capture_ca_mode", "auto")
        assert capture_ca.validate_external_ca_config() == []

    def test_external_mode_requires_ca_cert(self, monkeypatch):
        monkeypatch.setattr(settings, "capture_ca_mode", "external")
        monkeypatch.setattr(settings, "capture_ca_cert", None)
        monkeypatch.setattr(settings, "capture_ca_key", None)
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError) as excinfo:
            capture_ca.get_capture_ca()
        assert "NETVISOR_CAPTURE_CA_CERT" in str(excinfo.value)

    def test_external_mode_rejects_ca_key(self, external_env, tmp_path, monkeypatch):
        """INVARIANT: NV never touches the CA private key — configuring
        one in external mode is a loud config error."""
        monkeypatch.setattr(settings, "capture_ca_key", tmp_path / "ca.key")
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError) as excinfo:
            capture_ca.get_capture_ca()
        assert "NETVISOR_CAPTURE_CA_KEY" in str(excinfo.value)

    def test_external_mode_loads_cert_only(self, external_env, tmp_path, monkeypatch):
        ca = capture_ca.get_capture_ca()
        assert ca.source == "external"
        assert ca.key is None
        # A missing certificate file fails loudly too.
        monkeypatch.setattr(settings, "capture_ca_cert", tmp_path / "nope.crt")
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError):
            capture_ca.get_capture_ca()

    def test_sign_csr_refused_without_ca_key(self, external_env):
        with pytest.raises(CaptureCAError):
            capture_ca.sign_csr(_make_csr("defense-worker"))

    def test_dialer_pair_required_in_external_mode(self, external_env, monkeypatch):
        monkeypatch.setattr(settings, "capture_dialer_cert", None)
        monkeypatch.setattr(settings, "capture_dialer_key", None)
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError) as excinfo:
            capture_ca.ensure_nv_client_cert()
        assert "NETVISOR_CAPTURE_DIALER_CERT" in str(excinfo.value)

    def test_dialer_pair_honored_in_auto_mode(self, external_env, tmp_path, monkeypatch):
        """A provided dialer pair wins over auto-issuance in auto mode
        too (the auto-issued files are never written)."""
        op_cert_path, _, operator_cert = _operator_ca(tmp_path / "op")
        _, operator_key = _load_operator(tmp_path / "op")
        dialer_crt, dialer_key = _write_dialer_pair(
            tmp_path / "dialer", operator_cert, operator_key
        )
        monkeypatch.setattr(settings, "capture_ca_mode", "auto")
        monkeypatch.setattr(settings, "capture_ca_cert", op_cert_path)
        monkeypatch.setattr(settings, "capture_ca_key", tmp_path / "op" / "operator-ca.key")
        monkeypatch.setattr(settings, "capture_dialer_cert", dialer_crt)
        monkeypatch.setattr(settings, "capture_dialer_key", dialer_key)
        reset_capture_ca_cache()
        cert_pem, key_pem = capture_ca.ensure_nv_client_cert()
        assert cert_pem == dialer_crt.read_bytes().decode("ascii")
        assert key_pem == dialer_key.read_bytes().decode("ascii")
        assert not (external_env / "nv-mission-client.crt").exists()
        assert not (external_env / "nv-mission-client.key").exists()
        assert capture_ca.nv_client_cert_paths() == (dialer_crt, dialer_key)

    def test_dialer_pair_half_config_rejected(self, external_env, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "capture_dialer_cert", tmp_path / "d.crt")
        monkeypatch.setattr(settings, "capture_dialer_key", None)
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError) as excinfo:
            capture_ca.ensure_nv_client_cert()
        assert "together" in str(excinfo.value)

    def test_dialer_pair_mismatched_key_rejected(
        self, external_env, tmp_path, monkeypatch
    ):
        op_cert_path, _, operator_cert = _operator_ca(tmp_path / "op")
        _, operator_key = _load_operator(tmp_path / "op")
        dialer_crt, _ = _write_dialer_pair(tmp_path / "dialer", operator_cert, operator_key)
        # Swap in an unrelated key file.
        bogus = tmp_path / "bogus.key"
        bogus.write_bytes(
            ec.generate_private_key(ec.SECP256R1())
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        monkeypatch.setattr(settings, "capture_dialer_cert", dialer_crt)
        monkeypatch.setattr(settings, "capture_dialer_key", bogus)
        reset_capture_ca_cache()
        with pytest.raises(CaptureCAError) as excinfo:
            capture_ca.ensure_nv_client_cert()
        assert "does not match" in str(excinfo.value)
        assert op_cert_path.exists()

    def test_nv_client_cert_paths_resolution(self, external_env, tmp_path, monkeypatch):
        assert capture_ca.nv_client_cert_paths() == (
            external_env / "nv-mission-client.crt",
            external_env / "nv-mission-client.key",
        )
        provided_crt = tmp_path / "provided.crt"
        provided_crt.write_text("x", encoding="ascii")
        provided_key = tmp_path / "provided.key"
        monkeypatch.setattr(settings, "capture_dialer_cert", provided_crt)
        monkeypatch.setattr(settings, "capture_dialer_key", provided_key)
        assert capture_ca.nv_client_cert_paths() == (provided_crt, provided_key)


# ── Real TLS loopback with operator-signed material ────────────────────


class ExternalFakeAgent(FakeAgent):
    """FakeAgent whose host cert is signed by the OPERATOR PKI (what an
    agent presents after the external-CA enrollment flow)."""

    def __init__(self, cn: str, operator_cert: x509.Certificate, operator_key):
        super().__init__(cn)
        self._operator_cert = operator_cert
        self._operator_key = operator_key

    def _issue_agent_cert(self) -> tuple[str, str]:
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.cn)]))
            .sign(key, hashes.SHA256())
        )
        cert_path = Path(self._tmpdir.name) / "agent.crt"
        key_path = Path(self._tmpdir.name) / "agent.key"
        cert_path.write_text(
            _operator_cert_pem(self._operator_cert, self._operator_key, csr),
            encoding="ascii",
        )
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return str(cert_path), str(key_path)


@pytest.fixture()
def external_dialer_env(tmp_path, monkeypatch):
    """External-CA material + provided dialer pair + a fresh dialer
    thread (mirror of conftest's dialer_env, external-CA flavored)."""
    from src.services import chunk_ingest, mission_live
    from src.services import dialer as dialer_module

    ca_dir = tmp_path / "capture-ca"
    op_cert_path, _, operator_cert = _operator_ca(tmp_path / "op")
    _, operator_key = _load_operator(tmp_path / "op")
    dialer_crt, dialer_key = _write_dialer_pair(
        tmp_path / "dialer", operator_cert, operator_key
    )
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_mode", "external")
    monkeypatch.setattr(settings, "capture_ca_cert", op_cert_path)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_dialer_cert", dialer_crt)
    monkeypatch.setattr(settings, "capture_dialer_key", dialer_key)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    monkeypatch.setattr(settings, "capture_heartbeat_interval_sec", 4)
    dialer_module.reset_dialer()
    reset_capture_ca_cache()
    chunk_ingest.reset_stats()
    mission_live.reset_live_state()
    # Warm the cert-only CA + provided dialer pair BEFORE any thread dials.
    capture_ca.get_capture_ca()
    capture_ca.ensure_nv_client_cert()
    yield ca_dir
    dialer_module.reset_dialer()
    reset_capture_ca_cache()
    mission_live.reset_live_state()


def _make_dial_agent(db, cn: str, port: int) -> None:
    """Registry row pointing at the fake agent's listener, marked ONLINE
    (the create-mission pre-flight blocks non-online agents)."""
    agent_registry.upsert_agent(db, cn, listen_addr="127.0.0.1", listen_port=port)
    agent = agent_registry.get_agent(db, cn)
    agent.approved_manifest = {
        "approved_ports": [443],
        "allow_unfiltered_capture": False,
    }
    agent_registry.mark_online(db, cn)
    db.commit()


class TestExternalModeLoopback:
    def test_dialer_handshake_with_provided_cert(
        self, external_dialer_env, db, user, client
    ):
        _, token = user
        cn = _unique_cn("agent")
        operator_cert, operator_key = _load_operator(
            Path(str(external_dialer_env)).parent / "op"
        )
        with ExternalFakeAgent(cn, operator_cert, operator_key) as agent:
            _make_dial_agent(db, cn, agent.port)
            resp = client.post(
                "/api/capture/missions",
                json={
                    "reason": "external ca loopback",
                    "duration_sec": 300,
                    "tasks": [
                        {"agent_cn": cn, "filter": {"proto": "tcp", "ports": [443]}}
                    ],
                },
                cookies={"access_token": token},
            )
            assert resp.status_code == 201
            wait_until(
                lambda: agent.signature_results == [True],
                message="mission offer never reached the fake agent",
            )
            # The signed offer arrived over operator-anchored TLS: NV
            # presented the PROVIDED dialer cert, the fake agent verified
            # it against the operator PKI certificate, and NV verified the
            # operator-signed host cert. No CA key, no auto-issued dialer
            # pair was ever written.
            assert not (external_dialer_env / "capture-ca.key").exists()
            assert not (external_dialer_env / "nv-mission-client.crt").exists()
            assert not (external_dialer_env / "nv-mission-client.key").exists()