"""Capture CA + mission-signing material (Branch 2 slice 1).

The canonical-payload test pins the EXACT byte sequence from
netvisor-agent/internal/signature/signature_test.go — the Python signer
must match it byte-for-byte (PROTOCOL.md §3: canonicalization is part of
the protocol).
"""

import base64

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from src.config import settings
from src.services import capture_ca
from src.services.capture_ca import (
    CaptureCAError,
    canonical_mission_payload,
    get_capture_ca,
    get_signing_public_key_base64,
    sign_csr,
    sign_mission_payload,
)

# The literal pinned by netvisor-agent/internal/signature/signature_test.go
# (testPayload() canonical form). MUST NOT drift — it is the wire contract.
GO_PINNED_CANONICAL = (
    '{"mission_id":"11111111-2222-3333-4444-555555555555","host":"host-a",'
    '"owner":"alice","reason":"investigate prometheus scrape path",'
    '"interfaces":["eth0","ens3"],"filter":{"proto":"tcp","ports":[443,9090],'
    '"hosts":["10.0.0.5"]},"window_start":"2026-12-02T10:00:00Z",'
    '"window_end":"2026-12-02T10:05:00Z","max_bytes":104857600,'
    '"chunk_seconds":5,"issued_at":"2026-12-02T09:59:00Z"}'
)

# Same values as the Go test's testPayload().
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


@pytest.fixture()
def capture_env(tmp_path, monkeypatch):
    """Isolated capture material dirs + cold caches for one test."""
    ca_dir = tmp_path / "capture-ca"
    monkeypatch.setattr(settings, "capture_ca_dir", ca_dir)
    monkeypatch.setattr(settings, "capture_ca_cert", None)
    monkeypatch.setattr(settings, "capture_ca_key", None)
    monkeypatch.setattr(settings, "capture_signing_key", None)
    capture_ca.reset_capture_ca_cache()
    yield ca_dir
    capture_ca.reset_capture_ca_cache()


def _make_csr(cn: str = "worker-01") -> x509.CertificateSigningRequest:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]) if cn else x509.Name([])
    return (
        x509.CertificateSigningRequestBuilder()
        .subject_name(name)
        .sign(key, hashes.SHA256())
    )


# ── Canonical mission payload (protocol-pinned) ────────────────────────


class TestCanonicalMissionPayload:
    def test_matches_go_pinned_bytes(self):
        """Byte-identical to the Go signature test's expectedCanonical."""
        assert canonical_mission_payload(GO_PINNED_PAYLOAD) == GO_PINNED_CANONICAL.encode()

    def test_deterministic(self):
        first = canonical_mission_payload(GO_PINNED_PAYLOAD)
        second = canonical_mission_payload(GO_PINNED_PAYLOAD)
        assert first == second

    def test_filter_omitempty_semantics(self):
        """omitempty on ports/hosts/capture_all ONLY; proto always present;
        missing keys take Go zero values."""
        payload = {"mission_id": "m", "filter": {"proto": "any"}}
        expected = (
            '{"mission_id":"m","host":"","owner":"","reason":"","interfaces":null,'
            '"filter":{"proto":"any"},"window_start":"","window_end":"","max_bytes":0,'
            '"chunk_seconds":0,"issued_at":""}'
        )
        assert canonical_mission_payload(payload) == expected.encode()

        payload["filter"] = {"proto": "any", "capture_all": True}
        assert b'"filter":{"proto":"any","capture_all":true}' in canonical_mission_payload(payload)

        payload["filter"] = {"proto": "tcp", "ports": [], "hosts": []}
        assert b'"filter":{"proto":"tcp"}' in canonical_mission_payload(payload)

    def test_interfaces_nil_vs_empty(self):
        """Go slice semantics: missing/null -> null, [] -> []."""
        with_empty = dict(GO_PINNED_PAYLOAD, interfaces=[])
        assert b'"interfaces":[]' in canonical_mission_payload(with_empty)
        with_none = dict(GO_PINNED_PAYLOAD, interfaces=None)
        assert b'"interfaces":null' in canonical_mission_payload(with_none)
        assert b'"interfaces":null' in canonical_mission_payload({"mission_id": "x"})

    def test_html_escaping_disabled(self):
        """SetEscapeHTML(false): <, >, & stay raw (Go would write \\u003c...)."""
        payload = dict(GO_PINNED_PAYLOAD, reason='<cmd> & "quoted" > pipe')
        out = canonical_mission_payload(payload)
        assert b'<cmd> & \\"quoted\\" > pipe' in out
        assert b"\\u003c" not in out and b"\\u0026" not in out

    def test_go_control_char_escaping(self):
        """\\n/\\r/\\t/\\b/\\f short escapes; other C0 + U+2028/29 as \\uXXXX."""
        payload = dict(GO_PINNED_PAYLOAD, reason="a\nb\tc\x0bd\x08e\f g\u2028h")
        out = canonical_mission_payload(payload).decode()
        assert "a\\nb\\tc\\u000bd\\be\\f g\\u2028h" in out

    def test_utf8_and_non_ascii(self):
        payload = dict(GO_PINNED_PAYLOAD, reason="zażółć gęślą jaźń")
        out = canonical_mission_payload(payload)
        assert "zażółć gęślą jaźń".encode() in out  # raw UTF-8, not \uXXXX


# ── CA load-or-generate ────────────────────────────────────────────────


class TestCaptureCA:
    def test_auto_generated_and_idempotent_across_boots(self, capture_env):
        ca = get_capture_ca()
        assert ca.source == "generated"
        cert_path = capture_env / "capture-ca.crt"
        key_path = capture_env / "capture-ca.key"
        assert cert_path.exists() and key_path.exists()
        cn = ca.cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        assert cn == "NetVisor Capture CA"
        lifetime = ca.cert.not_valid_after_utc - ca.cert.not_valid_before_utc
        assert lifetime.days == capture_ca.CA_VALIDITY_DAYS
        serial_first = ca.cert.serial_number

        # "Second boot": cold cache, same directory -> same material.
        capture_ca.reset_capture_ca_cache()
        ca2 = get_capture_ca()
        assert ca2.source == "generated"
        assert ca2.cert.serial_number == serial_first

    def test_external_ca_loaded(self, capture_env, tmp_path, monkeypatch):
        generated = get_capture_ca()
        cert_path = capture_env / "capture-ca.crt"
        key_path = capture_env / "capture-ca.key"

        # Reconfigure to external material in a different directory.
        other_dir = tmp_path / "elsewhere"
        monkeypatch.setattr(settings, "capture_ca_dir", other_dir)
        monkeypatch.setattr(settings, "capture_ca_cert", cert_path)
        monkeypatch.setattr(settings, "capture_ca_key", key_path)
        capture_ca.reset_capture_ca_cache()

        ca = get_capture_ca()
        assert ca.source == "external"
        assert ca.cert.serial_number == generated.cert.serial_number

    def test_external_ca_mismatched_key_rejected(self, capture_env, tmp_path, monkeypatch):
        get_capture_ca()
        bogus_key = tmp_path / "bogus.key"
        bogus_key.write_bytes(
            ec.generate_private_key(ec.SECP256R1())
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        monkeypatch.setattr(settings, "capture_ca_cert", capture_env / "capture-ca.crt")
        monkeypatch.setattr(settings, "capture_ca_key", bogus_key)
        capture_ca.reset_capture_ca_cache()
        with pytest.raises(CaptureCAError):
            get_capture_ca()

    def test_half_external_config_rejected(self, capture_env, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "capture_ca_cert", tmp_path / "ca.crt")
        monkeypatch.setattr(settings, "capture_ca_key", None)
        capture_ca.reset_capture_ca_cache()
        with pytest.raises(CaptureCAError):
            get_capture_ca()

    def test_missing_external_files_rejected(self, capture_env, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "capture_ca_cert", tmp_path / "nope.crt")
        monkeypatch.setattr(settings, "capture_ca_key", tmp_path / "nope.key")
        capture_ca.reset_capture_ca_cache()
        with pytest.raises(CaptureCAError):
            get_capture_ca()

    def test_half_generated_material_never_overwritten(self, capture_env):
        """Corrupted first boot (only the key exists) must fail loudly, not
        silently overwrite audit-relevant material."""
        capture_env.mkdir(parents=True)
        (capture_env / "capture-ca.key").write_bytes(b"junk")
        with pytest.raises(CaptureCAError):
            get_capture_ca()


# ── sign_csr (host client-cert issuance) ───────────────────────────────


class TestSignCsr:
    def test_issues_cert_with_csr_cn(self, capture_env):
        csr = _make_csr("worker-01")
        cert = sign_csr(csr)
        cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        assert cn == "worker-01"
        issuer_cn = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        assert issuer_cn == "NetVisor Capture CA"
        # The cert carries the CSR's public key (agent keeps its private key).
        cert_pub = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        csr_pub = csr.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        assert cert_pub == csr_pub

    def test_client_cert_profile(self, capture_env):
        cert = sign_csr(_make_csr("worker-02"))
        bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        assert bc.ca is False
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert ExtendedKeyUsageOID.CLIENT_AUTH in eku
        lifetime = cert.not_valid_after_utc - cert.not_valid_before_utc
        assert lifetime.days == capture_ca.CLIENT_CERT_VALIDITY_DAYS

    def test_signed_by_ca_and_verifiable(self, capture_env):
        ca = get_capture_ca()
        cert = sign_csr(_make_csr("worker-03"))
        cert.verify_directly_issued_by(ca.cert)  # raises on mismatch


# ── NV mission-signing keypair + signature helper ──────────────────────


class TestMissionSigning:
    def test_sign_deterministic_and_verifiable(self, capture_env):
        canonical = canonical_mission_payload(GO_PINNED_PAYLOAD)
        sig1 = sign_mission_payload(canonical)
        sig2 = sign_mission_payload(canonical)
        assert sig1 == sig2  # ed25519 is deterministic
        assert len(sig1) == 64
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            base64.b64decode(get_signing_public_key_base64())
        )
        pub.verify(sig1, canonical)  # raises InvalidSignature on mismatch

    def test_tampered_payload_rejected(self, capture_env):
        canonical = canonical_mission_payload(GO_PINNED_PAYLOAD)
        sig = sign_mission_payload(canonical)
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            base64.b64decode(get_signing_public_key_base64())
        )
        with pytest.raises(InvalidSignature):
            pub.verify(sig, canonical + b" ")

    def test_signing_key_persisted_and_reloaded(self, capture_env):
        pub_b64_first = get_signing_public_key_base64()
        key_path = capture_env / "nv_signing.key"
        pub_path = capture_env / capture_ca.NV_SIGNING_PUB_FILENAME
        assert key_path.exists() and pub_path.exists()
        # nv_signing.pub: standard base64 of the raw 32 bytes (the format
        # the agent's ParsePublicKey accepts).
        assert len(base64.b64decode(pub_path.read_text().strip())) == 32
        assert pub_path.read_text().strip() == pub_b64_first

        capture_ca.reset_capture_ca_cache()  # "second boot"
        assert get_signing_public_key_base64() == pub_b64_first

    def test_external_signing_key_loaded(self, capture_env, tmp_path, monkeypatch):
        external = ed25519.Ed25519PrivateKey.generate()
        key_path = tmp_path / "external-signing.key"
        key_path.write_bytes(
            external.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        monkeypatch.setattr(settings, "capture_signing_key", key_path)
        capture_ca.reset_capture_ca_cache()
        expected = base64.b64encode(
            external.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
        ).decode()
        assert get_signing_public_key_base64() == expected
        # Public key exported for Ansible distribution.
        assert (capture_env / capture_ca.NV_SIGNING_PUB_FILENAME).read_text().strip() == expected
