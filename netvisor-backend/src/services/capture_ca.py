"""Capture PKI + mission-signing material (Branch 2, live capture).

Implements decision #10 ("mTLS, per-host client certs issued by the
platform CA at deploy time; CA external via config variable, auto-generated
if absent; agent private keys never leave the host — CSR flow"):

- TLS CA: loaded from NETVISOR_CAPTURE_CA_CERT/NETVISOR_CAPTURE_CA_KEY when
  both are configured, otherwise a self-signed ECDSA P-256 CA is generated
  on first use under data/capture-ca/ and persisted (idempotent across
  boots — the same material is reloaded, never regenerated). EXTERNAL-CA
  MODE (NETVISOR_CAPTURE_CA_MODE=external, issue #36) changes the CSR
  contract instead of the material: agent CSRs are queued PENDING for the
  operator's own PKI/HSM and NV NEVER touches (or even accepts) the CA
  private key — the CA CERT path alone becomes the required trust anchor
  and NETVISOR_CAPTURE_CA_KEY is rejected loudly. Auto-generated
  material is never touched in external mode.
- NV mission-signing keypair: ed25519, loaded from
  NETVISOR_CAPTURE_SIGNING_KEY when configured, otherwise generated and
  persisted under capture_ca_dir. The raw public key is exported as
  nv_signing.pub (standard base64 of the 32 raw bytes — the exact format
  the agents parse, see netvisor-agent ParsePublicKey) so Ansible can
  distribute it to agents at deploy time.
- NV outbound-mTLS client certificate (decision #10 / PROTOCOL.md §1):
  EC P-256 key + certificate with CN=NV_CLIENT_CN issued by the SAME
  capture CA, persisted under capture_ca_dir (nv-mission-client.crt/.key).
  The agent requires and verifies this certificate and checks the peer CN
  equals its nv_client_cn config before accepting missions.

Private keys AUTO-GENERATED under capture_ca_dir (capture-ca.key,
nv_signing.key) are stored Fernet-encrypted at rest when a server KEK is
resolvable — NETVISOR_ENCRYPTION_KEY (or the data/encryption.key
fallback), the SAME key that encrypts stored user LLM API keys
(src/services/crypto.py): one secret to manage, one reviewed
implementation. Without a usable KEK they are written as plaintext PEM
exactly as before, announced by a loud one-time warning. Loading is
mixed-mode: KEK-encrypted and plaintext PEM both load (a KEK added after
generation never locks the operator out); ciphertext that cannot be
decrypted fails LOUDLY with the manual fix and is never silently
regenerated (the existing CA must keep validating issued agent
certificates). nv-mission-client.key deliberately stays plaintext: the
dialer hands its file PATH to ssl.SSLContext.load_cert_chain(), which
parses the file itself (encrypting it needs a dialer-side change —
separate follow-up).

Mission signatures cover the CANONICAL JSON encoding of MissionPayload as
defined by netvisor-agent/docs/PROTOCOL.md §3 and pinned byte-for-byte by
netvisor-agent/internal/signature/signature_test.go. canonical_mission_payload()
reproduces Go encoding/json semantics exactly (verified by a test holding
the same literal): fixed struct field order, omitempty ONLY on
filter.ports/hosts/capture_all, HTML escaping disabled, compact, no
trailing newline. sign_mission_payload() signs exactly those bytes.

All key/cert material is created with restrictive permissions (0600, where
the OS honors them) and never appears in logs.
"""

import base64
import contextlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from src.config import settings
from src.logging import get_logger
from src.services import crypto

log = get_logger("capture_ca")

# Validity periods: CA 10 years (design: long-lived deployment material);
# host client certs 825 days (mobile-Safari-style upper bound for TLS
# certificates, comfortable for static agents).
CA_VALIDITY_DAYS = 3650
CLIENT_CERT_VALIDITY_DAYS = 825

# Exported public-key file (raw 32 bytes, standard base64) — consumed by
# Ansible to provision agents' pinned nv_signing_pubkey.
NV_SIGNING_PUB_FILENAME = "nv_signing.pub"

# NV's outbound-mTLS client certificate (decision #10 / PROTOCOL.md §1):
# NV presents a client certificate issued by the SAME capture CA; the
# agent requires and verifies it (RequireAndVerifyClientCert) and checks
# the peer CN equals its nv_client_cn config. The CN below MUST match the
# agent's nv_client_cn config (default netvisor-mission-service).
NV_CLIENT_CN = "netvisor-mission-service"
NV_CLIENT_CERT_FILENAME = "nv-mission-client.crt"
NV_CLIENT_KEY_FILENAME = "nv-mission-client.key"

# Canonical MissionPayload field order — PART OF THE PROTOCOL
# (PROTOCOL.md §3 "Signature coverage"; pinned by the Go signature test).
# Field order and omitempty MUST NOT drift from
# netvisor-agent/internal/protocol/messages.go.
_MISSION_FIELD_ORDER = (
    "mission_id",
    "host",
    "owner",
    "reason",
    "interfaces",
    "filter",
    "window_start",
    "window_end",
    "max_bytes",
    "chunk_seconds",
    "issued_at",
)


class CaptureCAError(Exception):
    """Capture PKI material is unusable (missing/mismatched files)."""


@dataclass
class CaptureCAMaterial:
    """The loaded-or-generated TLS CA used to sign agent/host certificates.

    key is None when the material was loaded CERT-ONLY (external-CA
    mode): the operator's PKI owns the private key, so nothing on the NV
    side can ever sign — see sign_csr().
    """

    cert: x509.Certificate
    key: object | None  # EC/RSA/Ed25519 private key matching cert.public_key()
    source: str  # "external" | "generated"


# ── Canonical mission payload encoding (Go-compatible) ─────────────────


def _go_json_string(value: str) -> str:
    """Encode one string exactly like Go encoding/json + SetEscapeHTML(false).

    Differences from Python json.dumps that matter here: HTML escaping is
    disabled (<, >, & pass through raw), \\b and \\f use the short escapes,
    U+2028/U+2029 are ALWAYS escaped (Go does so unconditionally for
    JavaScript safety), control bytes use lowercase \\u00xx, and invalid
    UTF-8 (lone surrogates) becomes U+FFFD like Go's RuneError handling.
    """
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        value = value.encode("utf-8", "replace").decode("utf-8")
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        elif code == 0x2028:
            out.append("\\u2028")
        elif code == 0x2029:
            out.append("\\u2029")
        else:
            out.append(ch)  # <, >, & stay raw: SetEscapeHTML(false)
    out.append('"')
    return "".join(out)


def _go_json_string_array(values: list[str] | None) -> str:
    """Go slice semantics: nil -> null, non-nil (incl. empty) -> [..]."""
    if values is None:
        return "null"
    return "[" + ",".join(_go_json_string(str(v)) for v in values) + "]"


def _canonical_filter(flt: Mapping | None) -> str:
    """Canonical Filter object: proto, ports, hosts, capture_all.

    omitempty applies to ports/hosts/capture_all ONLY (nil/empty/false are
    omitted entirely); proto is a plain string field (always emitted, "").
    Missing keys fall back to the Go zero values.
    """
    f = flt or {}
    parts = ['"proto":' + _go_json_string(str(f.get("proto", "") or ""))]
    ports = f.get("ports")
    if ports:  # omitempty: nil or empty -> omitted
        parts.append('"ports":[' + ",".join(str(int(p)) for p in ports) + "]")
    hosts = f.get("hosts")
    if hosts:  # omitempty: nil or empty -> omitted
        parts.append('"hosts":[' + ",".join(_go_json_string(str(h)) for h in hosts) + "]")
    if f.get("capture_all"):  # omitempty: false -> omitted
        parts.append('"capture_all":true')
    return "{" + ",".join(parts) + "}"


def canonical_mission_payload(payload: Mapping) -> bytes:
    """Deterministic JSON encoding of MissionPayload — the signed bytes.

    Mirrors Go encoding/json over the fixed MissionPayload struct
    (SetEscapeHTML(false), compact, UTF-8, no trailing newline). Missing
    top-level keys take Go zero values ("" / 0 / nil slice), so the output
    always matches what a Go verifier re-serializes from the decoded
    struct. Field order is part of the protocol and MUST NOT drift.
    """
    p = payload or {}
    parts = []
    for name in _MISSION_FIELD_ORDER:
        if name == "interfaces":
            value = _go_json_string_array(p.get("interfaces"))
        elif name == "filter":
            value = _canonical_filter(p.get("filter"))
        elif name in ("max_bytes", "chunk_seconds"):
            value = str(int(p.get(name) or 0))
        else:
            value = _go_json_string(str(p.get(name, "") or ""))
        parts.append(f'"{name}":{value}')
    return ("{" + ",".join(parts) + "}").encode("utf-8")


# ── NV mission-signing keypair (ed25519) ───────────────────────────────


def _load_ed25519_private_key(path: Path) -> ed25519.Ed25519PrivateKey:
    data = _read_private_key(path, "signing key")
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except (ValueError, TypeError) as exc:
        raise CaptureCAError(f"signing key {path} is not a readable PEM key: {exc}") from exc
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise CaptureCAError(f"signing key {path} is not an ed25519 private key")
    return key


def _persist_signing_key(key: ed25519.Ed25519PrivateKey, path: Path) -> None:
    _write_private_key(
        path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


def _export_public_key(key: ed25519.Ed25519PrivateKey, path: Path) -> None:
    """nv_signing.pub: standard base64 of the raw 32 public bytes.

    Exactly the format netvisor-agent's ParsePublicKey accepts (base64 or
    hex of the raw key; comments/whitespace tolerated).
    """
    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    path.write_text(base64.b64encode(raw).decode("ascii") + "\n", encoding="ascii")


class _SigningKeyHolder:
    """Cached NV mission-signing key (lazy load-or-generate)."""

    def __init__(self) -> None:
        self._key: ed25519.Ed25519PrivateKey | None = None

    def get(self) -> ed25519.Ed25519PrivateKey:
        if self._key is not None:
            return self._key
        if settings.capture_signing_key:
            self._key = _load_ed25519_private_key(Path(settings.capture_signing_key))
        else:
            self._key = self._load_or_generate()
        _export_public_key_best_effort(self._key)
        return self._key

    def _load_or_generate(self) -> ed25519.Ed25519PrivateKey:
        """Auto-generated keypath: persist under capture_ca_dir, load if present."""
        key_path = settings.capture_ca_dir / "nv_signing.key"
        if key_path.exists():
            return _load_ed25519_private_key(key_path)
        settings.capture_ca_dir.mkdir(parents=True, exist_ok=True)
        key = ed25519.Ed25519PrivateKey.generate()
        _persist_signing_key(key, key_path)
        log.info("Generated NV mission-signing key at %s", key_path)
        return key

    def reset(self) -> None:
        self._key = None


def _export_public_key_best_effort(key: ed25519.Ed25519PrivateKey) -> None:
    """Write nv_signing.pub into capture_ca_dir (stable path for Ansible).

    Best-effort when the key was loaded externally (read-only setups must
    still work); a failed write next to an auto-generated key would leave
    nothing behind, but the private key write already succeeded there.
    """
    try:
        settings.capture_ca_dir.mkdir(parents=True, exist_ok=True)
        _export_public_key(key, settings.capture_ca_dir / NV_SIGNING_PUB_FILENAME)
    except OSError as exc:
        log.warning("Could not write %s: %s", NV_SIGNING_PUB_FILENAME, exc)


def get_signing_public_key_base64() -> str:
    """NV mission-signing public key, standard base64 of the raw 32 bytes."""
    key = _SIGNING_KEY.get()
    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return base64.b64encode(raw).decode("ascii")


def sign_mission_payload(canonical_payload: bytes) -> bytes:
    """ed25519 signature over EXACTLY the canonical payload bytes.

    Caller passes canonical_mission_payload(...) output — the byte sequence
    pinned by netvisor-agent's signature_test.go. Raw 64-byte signature;
    the wire envelope carries it base64-encoded (slice 2).
    """
    return _SIGNING_KEY.get().sign(canonical_payload)


_SIGNING_KEY = _SigningKeyHolder()


# ── TLS CA (external or auto-generated) ────────────────────────────────


def _restrict(path: Path) -> None:
    """Restrict permissions to the owner where the OS honors it (no-op on Windows)."""
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


# ── Private keys at rest (Fernet envelope over the server KEK) ─────────


_KEK_WARNING_EMITTED = False


def _warn_no_kek_once(directory: Path) -> None:
    """Loud one-time warning: private keys are written plaintext (no KEK)."""
    global _KEK_WARNING_EMITTED
    if _KEK_WARNING_EMITTED:
        return
    _KEK_WARNING_EMITTED = True
    log.warning(
        "CAPTURE PRIVATE KEYS STORED UNENCRYPTED in %s: NETVISOR_ENCRYPTION_KEY"
        " is not usable (%s) — set a valid Fernet key to encrypt capture key"
        " material at rest",
        directory,
        crypto.encryption_issue(),
    )


def _write_private_key(path: Path, pem: bytes) -> None:
    """Persist a private key: KEK-encrypted when possible, plaintext PEM +
    loud one-time warning otherwise. Permissions stay 0600 either way."""
    if crypto.encryption_issue() is None:
        path.write_bytes(crypto.encrypt_bytes(pem) + b"\n")
    else:
        _warn_no_kek_once(path.parent)
        path.write_bytes(pem)
    _restrict(path)


def _read_private_key(path: Path, description: str) -> bytes:
    """Read a private-key file, decrypting KEK-protected content.

    Mixed mode: a KEK configured AFTER the key was written (plaintext file
    on disk) still loads — noted at info level, never a lockout. Content
    that is neither validly KEK-encrypted nor plaintext PEM fails LOUDLY,
    naming the cause and the manual fix; it is never silently regenerated
    (the existing CA must keep validating issued agent certificates).
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CaptureCAError(f"cannot read {description} {path}: {exc}") from exc
    kek_usable = crypto.encryption_issue() is None
    if kek_usable:
        try:
            return crypto.decrypt_bytes(data.strip())
        except (InvalidToken, ValueError):
            pass  # not our ciphertext (or KEK gone) -> fall through to plaintext
    if b"-----BEGIN" in data and b"PRIVATE KEY" in data:
        if kek_usable:
            log.info(
                "%s %s is stored unencrypted while a KEK is configured; a"
                " future regeneration would write it encrypted",
                description,
                path,
            )
        return data
    if kek_usable:
        raise CaptureCAError(
            f"{description} {path} could not be decrypted with"
            " NETVISOR_ENCRYPTION_KEY and is not plaintext PEM either — if the"
            " server encryption key was rotated, restore the previous key or"
            " re-provision this file manually (do NOT delete it and regenerate:"
            " the existing CA must keep validating issued agent certificates)"
        )
    raise CaptureCAError(
        f"{description} {path} is not a readable PEM private key — if it was"
        " written KEK-encrypted, set NETVISOR_ENCRYPTION_KEY to the same key"
        " used at write time (do NOT delete it and regenerate: the existing CA"
        " must keep validating issued agent certificates)"
    )


def _load_ca_from_paths(
    cert_path: Path, key_path: Path, source: str
) -> CaptureCAMaterial:
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise CaptureCAError(f"cannot read CA certificate {cert_path}: {exc}") from exc
    key_data = _read_private_key(key_path, "CA key")
    try:
        key = serialization.load_pem_private_key(key_data, password=None)
    except (ValueError, TypeError) as exc:
        raise CaptureCAError(f"CA key {key_path} is not a readable PEM key: {exc}") from exc
    # The key must be the cert's key — a mismatched pair would issue certs
    # no agent would accept (the agent verifies against the CA cert).
    cert_pub = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    key_pub = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if cert_pub != key_pub:
        raise CaptureCAError(
            f"CA key {key_path} does not match CA certificate {cert_path}"
        )
    return CaptureCAMaterial(cert=cert, key=key, source=source)


def cert_common_name(cert: x509.Certificate, *, issuer: bool = False) -> str:
    """The certificate's subject (or issuer with issuer=True) commonName
    as str ("" when absent) — the ONE shared name-extraction helper for
    the capture PKI (CSR-queue binding checks, audit details): attrs
    lookup + the bytes/str decode dance live here and nowhere else.
    """
    name = cert.issuer if issuer else cert.subject
    attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    if not attrs:
        return ""
    value = attrs[0].value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def validate_external_ca_config() -> list[str]:
    """Startup-time validation of the EXTERNAL-CA config (issue #36).

    Returns every config problem found (empty list = OK); never raises,
    never reads or generates key material — the material-side checks stay
    in get_capture_ca()/ensure_nv_client_cert(), which remain the hard
    lazy gate on the first CSR/dial. Called from startup_init() so a
    misconfigured external-CA deployment signals AT BOOT, not only on
    the first agent interaction.
    """
    problems: list[str] = []
    if settings.capture_ca_mode != "external":
        return problems
    if settings.capture_ca_key is not None:
        problems.append(
            "NETVISOR_CAPTURE_CA_KEY is set — external CA mode forbids it"
            " (NV never touches the CA private key)"
        )
    if settings.capture_ca_cert is None:
        problems.append(
            "NETVISOR_CAPTURE_CA_CERT is required — the operator PKI"
            " certificate is the trust anchor for agent certificates"
        )
    if (settings.capture_dialer_cert is None) != (settings.capture_dialer_key is None):
        problems.append(
            "NETVISOR_CAPTURE_DIALER_CERT and NETVISOR_CAPTURE_DIALER_KEY"
            " must be configured together (got only one)"
        )
    elif settings.capture_dialer_cert is None:
        problems.append(
            "NETVISOR_CAPTURE_DIALER_CERT/NETVISOR_CAPTURE_DIALER_KEY are"
            " required — the dialer client certificate must be PROVIDED"
            " (issued by the operator PKI), not auto-issued"
        )
    return problems


def _load_ca_cert_only(cert_path: Path) -> CaptureCAMaterial:
    """Load an external CA as a CERT-ONLY trust anchor (external-CA mode).

    The operator's PKI/HSM owns the private key; NV only needs the
    public certificate to verify agent certificates (dialer handshake)
    and as the issuer chain for the agent-presented peer certificates.
    A key configured alongside it is REJECTED by get_capture_ca(): the
    whole point of external-CA mode is that NV never touches the CA key.
    """
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise CaptureCAError(f"cannot read CA certificate {cert_path}: {exc}") from exc
    return CaptureCAMaterial(cert=cert, key=None, source="external")


def _load_or_generate_ca(directory: Path) -> CaptureCAMaterial:
    """Load persisted CA when present, else generate one (first boot).

    Both files must exist together — half-present material means a
    corrupted first boot and fails loudly instead of overwriting.
    """
    key_path = directory / "capture-ca.key"
    cert_path = directory / "capture-ca.crt"
    if cert_path.exists() and key_path.exists():
        return _load_ca_from_paths(cert_path, key_path, source="generated")
    if cert_path.exists() or key_path.exists():
        raise CaptureCAError(
            f"incomplete CA material in {directory}: "
            "capture-ca.crt and capture-ca.key must exist together"
        )
    directory.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "NetVisor Capture CA")]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))  # clock-skew headroom
        .not_valid_after(now + timedelta(days=CA_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _persist_signing_key_ec(key, key_path)
    log.info("Generated self-signed capture CA (ECDSA P-256) in %s", directory)
    return CaptureCAMaterial(cert=cert, key=key, source="generated")


def _persist_signing_key_ec(key: ec.EllipticCurvePrivateKey, path: Path) -> None:
    _write_private_key(
        path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


_CA_CACHE: CaptureCAMaterial | None = None


def get_capture_ca() -> CaptureCAMaterial:
    """Load-or-generate the TLS CA (cached per process).

    EXTERNAL-CA mode (NETVISOR_CAPTURE_CA_MODE=external): the operator's
    PKI issues every agent certificate, so the CA CERT path
    (NETVISOR_CAPTURE_CA_CERT) is REQUIRED as the trust anchor and is
    loaded CERT-ONLY (key=None) — and NETVISOR_CAPTURE_CA_KEY is
    REJECTED: NV never touches the CA private key in this mode (issue
    #36).

    AUTO mode (default, unchanged): external CA when both
    NETVISOR_CAPTURE_CA_CERT/KEY are configured; otherwise auto-generated
    under capture_ca_dir on first use and reused on every later boot
    (decision #10: auto-generated if absent).
    """
    global _CA_CACHE
    if _CA_CACHE is not None:
        return _CA_CACHE
    if settings.capture_ca_mode == "external":
        if settings.capture_ca_key is not None:
            raise CaptureCAError(
                "external CA mode forbids NETVISOR_CAPTURE_CA_KEY: NV never"
                " touches the CA private key — sign agent CSRs with the"
                " operator PKI and submit them back (issue #36)"
            )
        if settings.capture_ca_cert is None:
            raise CaptureCAError(
                "external CA mode requires NETVISOR_CAPTURE_CA_CERT (the"
                " operator PKI certificate is the trust anchor for agent"
                " certificates)"
            )
        material = _load_ca_cert_only(Path(settings.capture_ca_cert))
        _CA_CACHE = material
        log.info("Loaded external CA certificate (cert-only) from %s", settings.capture_ca_cert)
        return material
    cert_path, key_path = settings.capture_ca_cert, settings.capture_ca_key
    if (cert_path is None) != (key_path is None):
        raise CaptureCAError(
            "NETVISOR_CAPTURE_CA_CERT and NETVISOR_CAPTURE_CA_KEY must be "
            "configured together (got only one)"
        )
    if cert_path is not None and key_path is not None:
        material = _load_ca_from_paths(Path(cert_path), Path(key_path), source="external")
        log.info("Loaded external capture CA from %s", cert_path)
    else:
        material = _load_or_generate_ca(settings.capture_ca_dir)
    _CA_CACHE = material
    return material


def sign_csr(csr: x509.CertificateSigningRequest) -> x509.Certificate:
    """Issue a host client certificate from an agent CSR.

    Subject comes from the CSR (CN = host identity), key material stays on
    the agent (the CSR carries only the public key). Profile: ca=False,
    digitalSignature (+keyEncipherment for TLS 1.2 peers), EKU clientAuth
    AND serverAuth. The serverAuth EKU is REQUIRED, not cosmetic: the
    agent presents this same certificate as its TLS SERVER certificate
    (decision #11: NV dials the agent), and OpenSSL refuses a server
    certificate whose EKU lacks serverAuth ("unsuitable certificate
    purpose") — the dialer would never complete a handshake. clientAuth
    stays because Go's RequireAndVerifyClientCert verifies NV's client
    cert for the client purpose (extra EKUs are accepted).
    EXTERNAL-CA mode never reaches the signing path (the route queues the
    CSR PENDING first), so this function additionally refuses cert-only
    CA material loudly — defense in depth for the "NV never touches the
    CA key" invariant (issue #36).
    """
    ca = get_capture_ca()
    if ca.key is None:
        raise CaptureCAError(
            "certificate signing is unavailable: the CA was loaded without"
            " a private key (external CA mode — issue #36)"
        )
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(ca.cert.subject)
        .public_key(csr.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))  # clock-skew headroom
        .not_valid_after(now + timedelta(days=CLIENT_CERT_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]
            ),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(csr.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.cert.public_key()),
            critical=False,
        )
    )
    algorithm = (
        None if isinstance(ca.key, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    )
    return builder.sign(ca.key, algorithm)


def ensure_nv_client_cert() -> tuple[str, str]:
    """NV's outbound-mTLS client certificate as (cert_pem, key_pem).

    Resolution order (issue #36):
    1. PROVIDED VIA CONFIG — NETVISOR_CAPTURE_DIALER_CERT +
       NETVISOR_CAPTURE_DIALER_KEY (a matching pair, validated like the
       persisted one). Honored in BOTH modes; never auto-issued over.
    2. Legacy auto-issuance from the capture CA under capture_ca_dir
       (nv-mission-client.crt/.key) — AUTO mode only.
    EXTERNAL-CA mode REQUIRES the provided pair: auto-issuance would
    need the CA private key, which external mode forbids NV from
    touching.
    """
    return _NV_CLIENT_CERT.get()


def nv_client_cert_paths() -> tuple[Path, Path]:
    """The file paths the dialer hands to ssl.SSLContext.load_cert_chain.

    Mirrors ensure_nv_client_cert()'s resolution: config paths when the
    pair is provided, otherwise the persisted nv-mission-client files
    under capture_ca_dir (which ensure_nv_client_cert() either loaded or
    wrote — call it first).
    """
    if settings.capture_dialer_cert is not None:
        return Path(settings.capture_dialer_cert), Path(settings.capture_dialer_key)
    return (
        settings.capture_ca_dir / NV_CLIENT_CERT_FILENAME,
        settings.capture_ca_dir / NV_CLIENT_KEY_FILENAME,
    )


# ── NV outbound-mTLS client certificate (decision #10 / PROTOCOL.md §1) ─


class _NVClientCertHolder:
    """Cached NV mission-client certificate (lazy load-or-issue)."""

    def __init__(self) -> None:
        self._material: tuple[str, str] | None = None

    def get(self) -> tuple[str, str]:
        if self._material is None:
            self._material = self._resolve()
        return self._material

    def _resolve(self) -> tuple[str, str]:
        """Config-provided pair first, then the mode-dependent fallback.

        External-CA mode has NO fallback: without a provided pair it
        fails loudly instead of auto-issuing (the CA key must never be
        touched — issue #36)."""
        provided_cert, provided_key = (
            settings.capture_dialer_cert,
            settings.capture_dialer_key,
        )
        if (provided_cert is None) != (provided_key is None):
            raise CaptureCAError(
                "NETVISOR_CAPTURE_DIALER_CERT and NETVISOR_CAPTURE_DIALER_KEY"
                " must be configured together (got only one)"
            )
        if provided_cert is not None:
            return _load_nv_client_pair(Path(provided_cert), Path(provided_key))
        if settings.capture_ca_mode == "external":
            raise CaptureCAError(
                "external CA mode requires NETVISOR_CAPTURE_DIALER_CERT and"
                " NETVISOR_CAPTURE_DIALER_KEY: NV's dialer client"
                " certificate must be PROVIDED (issued by the operator"
                " PKI), not auto-issued (issue #36)"
            )
        return self._load_or_issue()

    def _load_or_issue(self) -> tuple[str, str]:
        """Load the persisted pair, or issue one from our own CA.

        Both files must exist together (mirror of the CA half-present
        rule): half-present material means a corrupted first boot and
        fails loudly instead of auto-overwriting.
        """
        cert_path = settings.capture_ca_dir / NV_CLIENT_CERT_FILENAME
        key_path = settings.capture_ca_dir / NV_CLIENT_KEY_FILENAME
        if cert_path.exists() and key_path.exists():
            return _load_nv_client_pair(cert_path, key_path)
        if cert_path.exists() or key_path.exists():
            raise CaptureCAError(
                f"incomplete NV client cert material in {settings.capture_ca_dir}: "
                f"{NV_CLIENT_CERT_FILENAME} and {NV_CLIENT_KEY_FILENAME} must "
                "exist together"
            )
        settings.capture_ca_dir.mkdir(parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NV_CLIENT_CN)])
            )
            .sign(key, hashes.SHA256())
        )
        # Issued via the existing sign_csr() so NV's client cert uses the
        # same mTLS profile as the agents' certificates.
        cert = sign_csr(csr)
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        _restrict(key_path)
        _restrict(cert_path)
        # Path only in the log, never key material.
        log.info(
            "Issued NV mission client certificate (CN=%s) in %s",
            NV_CLIENT_CN,
            settings.capture_ca_dir,
        )
        return (
            cert_path.read_bytes().decode("ascii"),
            key_path.read_bytes().decode("ascii"),
        )

    def reset(self) -> None:
        self._material = None


def _load_nv_client_pair(cert_path: Path, key_path: Path) -> tuple[str, str]:
    """Load the persisted cert/key pair with one light sanity check: the
    key must match the certificate's public key (a mismatched pair would
    fail every mTLS handshake; fail loudly, never auto-overwrite)."""
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise CaptureCAError(
            f"cannot load NV client cert material from {cert_path}: {exc}"
        ) from exc
    cert_pub = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    key_pub = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if cert_pub != key_pub:
        raise CaptureCAError(
            f"NV client key {key_path} does not match certificate {cert_path}"
        )
    return cert_path.read_bytes().decode("ascii"), key_path.read_bytes().decode("ascii")


_NV_CLIENT_CERT = _NVClientCertHolder()


def reset_capture_ca_cache() -> None:
    """Drop cached CA + signing key + NV client cert (tests / config reload)."""
    global _CA_CACHE, _KEK_WARNING_EMITTED
    _CA_CACHE = None
    _KEK_WARNING_EMITTED = False
    _SIGNING_KEY.reset()
    _NV_CLIENT_CERT.reset()
