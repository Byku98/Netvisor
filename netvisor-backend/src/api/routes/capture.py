"""Machine-facing capture-agent endpoints (Branch 2, live capture).

Currently only the CSR issuance endpoint: agents deployed by Ansible
request their host client certificate here (design decision #10 — agent
private keys never leave the host). Protected by a static deploy token,
NOT by user JWTs: this endpoint is for machines during provisioning, and
it is disabled entirely unless NETVISOR_CAPTURE_DEPLOY_TOKEN is set.

Mission API, dialer, chunk ingest and SSE are later slices.
"""

import secrets

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session as DbSession

from src.config import settings
from src.db.engine import get_db
from src.logging import get_logger
from src.schemas.capture import AgentCsrRequest, AgentCsrResponse
from src.services import agent_registry, capture_audit
from src.services.capture_ca import CaptureCAError, get_capture_ca, sign_csr

router = APIRouter()
log = get_logger("capture")

# Cert CN (= host identity) must fit the registry column.
_MAX_AGENT_CN_LEN = 255


def _deploy_token_ok(authorization: str | None) -> bool:
    """Constant-time Bearer-token check; never logs the token itself."""
    expected = settings.capture_deploy_token
    if not expected:
        return False  # token unset -> endpoint disabled
    supplied = ""
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[len("bearer "):].strip()
    if not supplied:
        return False
    return secrets.compare_digest(supplied, expected)


def _csr_common_name(csr: x509.CertificateSigningRequest) -> str | None:
    attrs = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if not attrs:
        return None
    value = attrs[0].value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _ca_subject_cn(ca) -> str:
    """CA cert subject CN for audit detail (best effort)."""
    attrs = ca.cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else ""


@router.post("/agents/csr", response_model=AgentCsrResponse)
def submit_agent_csr(
    body: AgentCsrRequest,
    authorization: str | None = Header(default=None),
    db: DbSession = Depends(get_db),
) -> AgentCsrResponse:
    """Issue a host client certificate for a capture agent (machine-facing).

    - 403 when the deploy token is unset (endpoint disabled) or wrong —
      the token value itself is never logged.
    - 400 for an unparseable or self-inconsistent CSR.
    - 422 when the CSR subject carries no commonName (CN = host identity).
    - 200 with the issued certificate PEM; the agent registry row is
      upserted and an `agent_issued` audit row appended.
    """
    if not _deploy_token_ok(authorization):
        if settings.capture_deploy_token:
            log.warning("CSR request refused: invalid deploy token")
        else:
            log.warning("CSR request refused: deploy token not configured")
        raise HTTPException(status_code=403, detail="invalid or missing deploy token")

    try:
        csr = x509.load_pem_x509_csr(body.csr_pem.encode())
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=400, detail="body.csr_pem is not a parseable PEM CSR"
        ) from None
    if not csr.is_signature_valid:
        raise HTTPException(status_code=400, detail="CSR public-key signature invalid")

    cn = _csr_common_name(csr)
    if not cn:
        raise HTTPException(
            status_code=422,
            detail="CSR subject must contain a commonName (CN = host identity)",
        )
    if len(cn) > _MAX_AGENT_CN_LEN:
        raise HTTPException(
            status_code=422, detail=f"CSR commonName exceeds {_MAX_AGENT_CN_LEN} chars"
        )

    try:
        cert = sign_csr(csr)  # get_capture_ca() inside; material cached
    except CaptureCAError as exc:
        # Server-side misconfiguration, not the caller's fault. Never logs
        # key material or paths' contents.
        log.error("Capture CA unavailable for CSR issuance: %s", exc)
        raise HTTPException(
            status_code=500, detail="capture CA unavailable (server misconfiguration)"
        ) from None

    agent_registry.upsert_agent(
        db,
        cn,
        listen_addr=body.listen_addr,
        listen_port=body.listen_port,
    )
    capture_audit.record_audit(
        db,
        "agent_issued",
        agent_cn=cn,
        detail={
            "listen_addr": body.listen_addr,
            "listen_port": body.listen_port,
            "issuer": _ca_subject_cn(get_capture_ca()),
        },
    )
    db.commit()
    log.info("Issued capture agent certificate for CN=%s", cn)
    return AgentCsrResponse(
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    )
