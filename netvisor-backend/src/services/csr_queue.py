"""External-CA CSR queue (issue #36, external-CA mode).

In external-CA mode (NETVISOR_CAPTURE_CA_MODE=external) NV NEVER signs
agent CSRs and never touches the CA private key. Instead every CSR lands
here as a PENDING request; the operator retrieves it, signs it with
their OWN PKI/HSM, and submits the signed certificate back through
PUT /api/capture/agents/{cn}/certificate. The agent's next CSR retry
receives the operator-signed certificate.

Binding invariant: a delivered certificate belongs to EXACTLY the CSR
public key the operator signed. The binding is the CSR public key's
SPKI sha256 (public_key_sha256) — compared on every retry and delivery,
so a caller presenting a different key pair for the same CN never
receives somebody else's certificate (409; the operator re-delivers
explicitly).

AUTO-CA mode (default) never touches this module: the CSR endpoint
issues immediately and the queue stays empty.
"""

import hashlib
from datetime import UTC, datetime

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from sqlalchemy.orm import Session as DbSession

from src.db.models import CaptureCsrRequest
from src.logging import get_logger

log = get_logger("csr_queue")

# Request lifecycle states (capture_csr_requests.status).
STATUS_PENDING = "pending"
STATUS_DELIVERED = "delivered"


class CsrQueueError(Exception):
    """CSR queue operation failed (the route maps these to HTTP)."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class CsrQueueNotFound(CsrQueueError):
    """No CSR request exists for the given CN (-> 404)."""


class CsrQueueInvalid(CsrQueueError):
    """The submitted certificate is unusable (-> 400)."""


class CsrQueueConflict(CsrQueueError):
    """A certificate is bound to a different CSR key (-> 409)."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def public_key_sha256(public_key) -> str:
    """Hex sha256 over the public key's DER SubjectPublicKeyInfo.

    The compact CSR-to-certificate binding: identical keys hash equal
    regardless of PEM/formatting differences.
    """
    der = public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()


def _cert_common_name(cert: x509.Certificate) -> str | None:
    """The certificate's subject CN (None when absent)."""
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if not attrs:
        return None
    value = attrs[0].value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def get_request(db: DbSession, cn: str) -> CaptureCsrRequest | None:
    return db.query(CaptureCsrRequest).filter(CaptureCsrRequest.cn == cn).first()


def upsert_request(
    db: DbSession,
    cn: str,
    *,
    csr_pem: str,
    key_sha256: str,
    listen_addr: str | None = None,
    listen_port: int | None = None,
) -> CaptureCsrRequest:
    """Create or refresh the CSR request for CN.

    Upsert semantics (one row per CN, like the agent registry):
    - no row -> create PENDING;
    - PENDING row -> the presented CSR REPLACES it (same key = idempotent
      retry with refreshed metadata; different key = the agent lost its
      key and re-enrolled — no certificate is bound yet, so the new
      request simply wins);
    - DELIVERED row + SAME key -> unchanged (the retry fetches the
      stored certificate);
    - DELIVERED row + DIFFERENT key -> CsrQueueConflict: the delivered
      certificate must never be handed to a different key pair. The
      operator re-delivers explicitly (PUT again) to re-bind.
    """
    row = get_request(db, cn)
    if row is None:
        row = CaptureCsrRequest(
            cn=cn,
            csr_pem=csr_pem,
            public_key_sha256=key_sha256,
            listen_addr=listen_addr,
            listen_port=listen_port,
            status=STATUS_PENDING,
        )
        db.add(row)
        return row
    if row.public_key_sha256 == key_sha256:
        # Idempotent retry: refresh the request metadata and the
        # declared listen endpoint (never the certificate).
        row.csr_pem = csr_pem
        if listen_addr is not None:
            row.listen_addr = listen_addr
        if listen_port is not None:
            row.listen_port = listen_port
        return row
    if row.status == STATUS_DELIVERED:
        raise CsrQueueConflict(
            f"a certificate is already delivered for CN={cn} bound to a"
            " different CSR public key — have the operator re-deliver it"
            f" (PUT /api/capture/agents/{cn}/certificate) after signing the"
            " new CSR"
        )
    # PENDING row with a different key: replace the request outright.
    log.info(
        "CSR request for CN=%s replaced (public key changed); status stays pending",
        cn,
    )
    row.csr_pem = csr_pem
    row.public_key_sha256 = key_sha256
    row.status = STATUS_PENDING
    row.cert_pem = None
    row.delivered_at = None
    row.delivered_by = None
    row.requested_at = _now_utc()
    if listen_addr is not None:
        row.listen_addr = listen_addr
    if listen_port is not None:
        row.listen_port = listen_port
    return row


def deliver_cert(
    db: DbSession,
    cn: str,
    *,
    cert_pem: str,
    actor_user_id: str | None,
) -> CaptureCsrRequest:
    """Bind the operator-signed certificate to the pending CSR request.

    Validates shape and binding: parseable PEM certificate, subject CN
    equal to the request CN (no cross-host grant), public key equal to
    the queued CSR's public key (the operator signed THIS CSR). The
    certificate chain itself is NOT verified here — the operator's PKI
    owns issuance; the dialer's TLS layer enforces the trust anchor at
    connection time.
    """
    row = get_request(db, cn)
    if row is None:
        raise CsrQueueNotFound(f"no CSR request exists for CN={cn}")
    try:
        cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
    except (ValueError, TypeError):
        raise CsrQueueInvalid(
            "body.cert_pem is not a parseable PEM certificate"
        ) from None
    subject_cn = _cert_common_name(cert)
    if not subject_cn:
        raise CsrQueueInvalid("certificate subject must contain a commonName")
    if subject_cn != cn:
        raise CsrQueueInvalid(
            f"certificate subject CN ({subject_cn}) does not match the"
            f" request CN ({cn})"
        )
    if public_key_sha256(cert.public_key()) != row.public_key_sha256:
        raise CsrQueueInvalid(
            "certificate public key does not match the pending CSR — sign"
            f" the CSR queued for CN={cn}"
        )
    row.cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    row.status = STATUS_DELIVERED
    row.delivered_at = _now_utc()
    row.delivered_by = actor_user_id
    return row


def list_requests(
    db: DbSession, status: str | None = None
) -> list[CaptureCsrRequest]:
    """Queue rows for the operator, pending first then by CN (stable)."""
    query = db.query(CaptureCsrRequest)
    if status is not None:
        query = query.filter(CaptureCsrRequest.status == status)
    rows = query.all()
    rows.sort(key=lambda r: (r.status != STATUS_PENDING, r.cn))
    return rows