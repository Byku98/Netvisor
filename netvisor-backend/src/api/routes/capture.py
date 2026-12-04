"""Capture-agent endpoints (Branch 2, live capture).

Two audiences share this router:

- Machine-facing CSR issuance (/agents/csr): agents deployed by Ansible
  request their host client certificate here (design decision #10 —
  agent private keys never leave the host). Protected by a static deploy
  token, NOT by user JWTs; disabled entirely unless
  NETVISOR_CAPTURE_DEPLOY_TOKEN is set.
- Owner-scoped mission API (/capture/missions): browser-facing, JWT
  cookie auth, strict per-user ownership (decision #21). The dialer is
  notified fire-and-forget after commit — a dispatch failure never fails
  the request (reconnects/retries are the dialer's own concern).
"""

import secrets

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session as DbSession

from src.auth.dependencies import require_auth
from src.config import settings
from src.db.engine import get_db
from src.db.models import CaptureMission, User
from src.logging import get_logger
from src.schemas.capture import (
    AgentCsrRequest,
    AgentCsrResponse,
    MissionCreateRequest,
    MissionOut,
)
from src.services import agent_registry, capture_audit, dialer, mission_service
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


# ── Mission API (owner-scoped, JWT cookie) ─────────────────────────────


def _task_to_dict(task) -> dict:
    return {
        "id": task.id,
        "agent_cn": task.agent_cn,
        "state": task.state,
        "filter_json": task.filter_json,
        "interfaces": task.interfaces,
        # Per-host detail (refusal codes, counters) starts flowing with
        # Per-host detail (refusal codes, counters) flows in with the
        # dialer's mission_status/mission_refuse handling (audit rows).
        "detail": None,
    }


def mission_to_dict(mission: CaptureMission) -> dict:
    """MissionOut-shaped dict built explicitly (task detail is not a DB
    column, so from_attributes would not cover the task rows)."""
    return {
        "id": mission.id,
        "reason": mission.reason,
        "state": mission.state,
        "created_at": mission.created_at,
        "started_at": mission.started_at,
        "ended_at": mission.ended_at,
        "requested_duration_sec": mission.requested_duration_sec,
        "bundled_bytes": mission.bundled_bytes,
        "tasks": [_task_to_dict(task) for task in mission.tasks],
    }


def _notify_dialer(notify, mission_id: str) -> None:
    """Fire-and-forget dialer notification: a dispatch failure must never
    fail an already-committed request (the dialer owns retries/reconnects)."""
    try:
        notify(mission_id)
    except Exception:
        log.exception("dialer notification failed for mission %s", mission_id)


@router.post("/capture/missions", status_code=201, response_model=MissionOut)
def create_mission(
    body: MissionCreateRequest,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Create a live-capture mission (decision #14: the record IS the
    claim; owner comes from the JWT).

    400 for validation failures (unknown agent, unapproved ports, ...),
    409 when a host is at its per-agent concurrency cap (decision #20).
    """
    mission = mission_service.create_mission(db, current_user, body)
    _notify_dialer(dialer.notify_mission_created, mission.id)
    log.info(
        "Mission %s created by user %s (%d tasks)",
        mission.id,
        current_user.username,
        len(body.tasks),
    )
    return mission_to_dict(mission)


@router.get("/capture/missions", response_model=list[MissionOut])
def list_missions(
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> list[dict]:
    """List the caller's own missions, newest first (decision #21)."""
    return [
        mission_to_dict(mission)
        for mission in mission_service.list_missions(db, current_user.id)
    ]


@router.get("/capture/missions/{mission_id}", response_model=MissionOut)
def get_mission(
    mission_id: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Mission detail, own-only: foreign or missing ids both answer 404
    (no existence leak — decision #21)."""
    mission = mission_service.get_own_mission(db, mission_id, current_user.id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found")
    return mission_to_dict(mission)


@router.post("/capture/missions/{mission_id}/stop", response_model=MissionOut)
def stop_mission(
    mission_id: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Request a mission stop (audit + dialer delivery; the agent's
    mission_status frames drive the actual state machine).

    404 own-only like the detail endpoint; 409 when the mission already
    reached a terminal state.
    """
    mission = mission_service.get_own_mission(db, mission_id, current_user.id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found")
    mission_service.stop_mission(db, mission, current_user)
    _notify_dialer(dialer.notify_mission_stop, mission.id)
    log.info("Mission %s stop requested by user %s", mission.id, current_user.username)
    return mission_to_dict(mission)
