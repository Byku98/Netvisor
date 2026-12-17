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
- Agent list (GET /capture/agents): same JWT audience, serving the
  registered agents (capability sheet + approved manifest + connection
  state) to the FE capture page.
- Agent manifest approval (PUT /capture/agents/{cn}/manifest): same JWT
  audience — upserts the agent's allowlist manifest (the ONLY write path
  for approved_manifest; issue #14) and audits `manifest_approved`.

SSE live stream — GET /capture/missions/{mission_id}/stream (slice 3
milestone B; event payloads as consumed by the frontend, one merged
growing graph per mission, design decisions #7/#19):

- media type text/event-stream; owner-scoped exactly like the other
  mission endpoints (foreign or missing ids answer 404, no existence
  leak); cookie auth works with EventSource out of the box.
- ``event: snapshot`` — the CURRENT full state, sent on connect and once
  more as the FINAL event before a clean close on a terminal state:
    {"mission": {"id", "state", "started_at", "ended_at",
                 "bundled_bytes", "session_id"},
     "topology": {"sessionId", "filename", "elements": {"nodes": [...],
                 "edges": [...]}, "stats": {...}},     # TopologyResponse
     "counters": {"chunks_stored", "chunks_applied", "chunk_bytes",
                  "bundled_bytes"}}
  ``topology`` is byte-shape-compatible with GET /api/sessions/{id}/
  topology (Cytoscape nodes/edges/stats), so the FE paints it with the
  same renderer; ``bundled_bytes`` counts UNCOMPRESSED pcap bytes;
  ``session_id`` is null until the mission finalized into its standard
  session (slice 4).
- ``event: delta`` — sent as chunks are applied; carries ONLY the
  new/updated elements (the FE merges by element id):
    {"seq": <agent chunk seq just applied>, "agent_cn": "<host>",
     "elements": {"nodes": [...], "edges": [...]},
     "stats": {...},                       # full SessionStats after merge
     "counters": {...}}                    # same shape as in snapshot
- ``event: status`` — mission state changes
  (running/stopped/orphaned/failed/...): {"state": "...", "detail"?: "..."}
- keepalive: a ``: keepalive`` comment every
  NETVISOR_CAPTURE_SSE_KEEPALIVE_SEC (default 15) while idle, so proxies
  do not kill the stream; the stream CLOSES cleanly right after the final
  snapshot once the mission reaches a terminal state.
"""

import secrets
from typing import Literal

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session as DbSession

from src.auth.dependencies import require_auth
from src.config import settings
from src.db.engine import get_db
from src.db.models import CaptureAgent, CaptureCsrRequest, CaptureMission, User
from src.db.models import (
    Session as SessionModel,
)
from src.logging import get_logger
from src.schemas.capture import (
    AgentCertDeliverRequest,
    AgentCsrPendingResponse,
    AgentCsrRequest,
    AgentCsrResponse,
    AgentManifestRequest,
    AgentPendingCsrOut,
    CaptureAgentOut,
    MissionCreateRequest,
    MissionOut,
)
from src.services import (
    agent_registry,
    capture_audit,
    capture_lifecycle,
    csr_queue,
    dialer,
    mission_live,
    mission_service,
)
from src.services.capture_ca import (
    CaptureCAError,
    cert_common_name,
    get_capture_ca,
    sign_csr,
)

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


@router.post(
    "/agents/csr",
    response_model=AgentCsrResponse,
    responses={
        202: {
            "model": AgentCsrPendingResponse,
            "description": "EXTERNAL-CA mode: the CSR is queued PENDING"
            " for the operator (issue #36); retry the identical CSR to"
            " receive the delivered certificate",
        }
    },
)
def submit_agent_csr(
    body: AgentCsrRequest,
    authorization: str | None = Header(default=None),
    db: DbSession = Depends(get_db),
) -> AgentCsrResponse | JSONResponse:
    """Issue a host client certificate for a capture agent (machine-facing).

    - 403 when the deploy token is unset (endpoint disabled) or wrong —
      the token value itself is never logged.
    - 400 for an unparseable or self-inconsistent CSR.
    - 422 when the CSR subject carries no commonName (CN = host identity).
    - AUTO-CA mode (default): 200 with the issued certificate PEM; the
      agent registry row is upserted and an `agent_issued` audit row
      appended.
    - EXTERNAL-CA mode (NETVISOR_CAPTURE_CA_MODE=external, issue #36):
      NV never issues and never touches the CA key. First submission →
      202 {"pending": true, "cn": ...} with the CSR queued PENDING
      (audit `agent_csr_pending`). The operator signs it with their own
      PKI/HSM and submits the certificate back (PUT
      /api/capture/agents/{cn}/certificate); a retry with the IDENTICAL
      CSR then answers 200 {cert_pem} with the operator-signed
      certificate (registry row upserted, audit `agent_issued` with
      detail.mode="external"). A retry presenting a DIFFERENT public key
      while a certificate is delivered answers 409 (the operator
      re-delivers explicitly).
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

    if settings.capture_ca_mode == "external":
        return _handle_external_csr(db, body, csr, cn)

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


def _handle_external_csr(
    db: DbSession, body: AgentCsrRequest, csr: x509.CertificateSigningRequest, cn: str
) -> AgentCsrResponse | JSONResponse:
    """External-CA branch of POST /api/agents/csr (issue #36).

    Queue the CSR as PENDING for the operator, or return the
    operator-delivered certificate to the agent whose CSR public key
    matches it. NV performs NO signing here (the CA key is never
    configured in external mode) — the queue is the only state this
    branch creates.
    """
    key_sha256 = csr_queue.public_key_sha256(csr.public_key())
    try:
        row = csr_queue.upsert_request(
            db,
            cn,
            csr_pem=body.csr_pem,
            key_sha256=key_sha256,
            listen_addr=body.listen_addr,
            listen_port=body.listen_port,
        )
    except csr_queue.CsrQueueConflict as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from None

    if row.status != csr_queue.STATUS_DELIVERED:
        capture_audit.record_audit(
            db,
            "agent_csr_pending",
            agent_cn=cn,
            detail={
                "listen_addr": body.listen_addr,
                "listen_port": body.listen_port,
            },
        )
        db.commit()
        log.info(
            "CSR queued PENDING for CN=%s (external CA mode; operator signs)", cn
        )
        payload = AgentCsrPendingResponse(cn=cn)
        return JSONResponse(status_code=202, content=payload.model_dump())

    # The operator already delivered a certificate bound to this CSR
    # public key: hand it out (this IS the "issue" moment from the
    # agent's point of view — same registry/audit side effects as the
    # auto-CA issuance, with mode provenance in the detail).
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
            "issuer": _delivered_cert_issuer_cn(row),
            "mode": "external",
        },
    )
    db.commit()
    log.info("Delivered operator-signed certificate to agent CN=%s", cn)
    return AgentCsrResponse(cert_pem=row.cert_pem)


def _delivered_cert_issuer_cn(row: CaptureCsrRequest) -> str:
    """The delivered certificate's ISSUER CN for audit detail (best
    effort — the operator PKI's identity, not NV's)."""
    try:
        cert = x509.load_pem_x509_certificate(row.cert_pem.encode("ascii"))
    except (ValueError, TypeError):
        return ""
    return cert_common_name(cert, issuer=True)


# ── Agent list (owner-scoped, JWT cookie) ──────────────────────────────


def agent_to_dict(agent: CaptureAgent) -> dict:
    """CaptureAgentOut-shaped dict built explicitly (allowlist-style, like
    mission_to_dict — the registry row holds no secrets today, but the
    serialization must never grow one by accident)."""
    return {
        "cn": agent.cn,
        "display_hostname": agent.display_hostname,
        "status": agent.status,
        "last_seen_at": agent.last_seen_at,
        "listen_addr": agent.listen_addr,
        "listen_port": agent.listen_port,
        "capabilities": agent.capabilities,
        "approved_manifest": agent.approved_manifest,
    }


@router.get("/capture/agents", response_model=list[CaptureAgentOut])
def list_capture_agents(
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> list[dict]:
    """List every registered capture agent for the FE capture page.

    ``status`` IS the online/offline source of truth: the dialer's
    connection handler AND the periodic agent liveness probe mark agents
    online/offline (agent_registry.mark_online/mark_offline) — never
    recomputed here.
    ``capabilities`` is the sheet stored from the agent's last hello (null
    for an agent that registered but never connected); the approved
    manifest is served exactly as stored. Sort: online first, then
    everything else by CN (stable and deterministic). 401 without a valid
    JWT cookie (missions are JWT-only).
    """
    agents = db.query(CaptureAgent).all()
    agents.sort(key=lambda agent: (agent.status != "online", agent.cn))
    return [agent_to_dict(agent) for agent in agents]


# ── Agent manifest approval (owner-scoped, JWT cookie) ─────────────────


@router.put("/capture/agents/{cn}/manifest", response_model=CaptureAgentOut)
def approve_agent_manifest(
    cn: str,
    body: AgentManifestRequest,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Approve (upsert) a capture agent's allowlist manifest.

    Writes CaptureAgent.approved_manifest — the exact object mission
    validation consumes (mission_service._validate_task: task filter
    ports must be members of approved_ports; unfiltered capture stays
    gated by allow_unfiltered_capture, which this endpoint ALWAYS stores
    as False — conservative PoC default, unfiltered capture remains a
    deploy-time decision on the agent's own allowlist file).

    AUTH NOTE (deliberate PoC semantics): this repo has no admin role
    and the deployment is single-operator — any logged-in user may
    approve a manifest, same JWT cookie audience as the agent list and
    mission API.

    404 for an unknown CN. The body REPLACES the whole stored manifest
    (full upsert, not a merge — re-approving resets
    allow_unfiltered_capture to False). A `manifest_approved` audit row
    is appended with the approver's identity.
    """
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        raise HTTPException(status_code=404, detail="Capture agent not found")
    manifest: dict = {
        # Already validated/sorted by AgentManifestRequest (ints, unique,
        # 1-65535) — the exact shape mission validation's membership
        # checks and the FE ApprovedManifest type expect.
        "approved_ports": body.approved_ports,
        "approved_interfaces": body.approved_interfaces,
        "allow_unfiltered_capture": False,
    }
    if body.notes is not None:
        manifest["notes"] = body.notes
    agent.approved_manifest = manifest
    capture_audit.record_audit(
        db,
        "manifest_approved",
        actor_user_id=current_user.id,
        agent_cn=cn,
        detail={
            "approved_by": current_user.username,
            "approved_manifest": manifest,
        },
    )
    db.commit()
    log.info("Manifest approved for agent CN=%s by user %s", cn, current_user.username)
    # Same response shape as the agents list endpoint (attributes refresh
    # from the committed row — proves what actually persisted).
    return agent_to_dict(agent)


# ── External-CA CSR queue (operator-facing, JWT cookie, issue #36) ─────


def csr_request_to_dict(row: CaptureCsrRequest) -> dict:
    """AgentPendingCsrOut-shaped dict built explicitly (allowlist-style
    like agent_to_dict — public material only, never a private key)."""
    return {
        "cn": row.cn,
        "csr_pem": row.csr_pem,
        "listen_addr": row.listen_addr,
        "listen_port": row.listen_port,
        "requested_at": row.requested_at,
        "status": row.status,
        "cert_pem": row.cert_pem,
        "delivered_at": row.delivered_at,
    }


@router.get("/capture/agents/pending-csrs", response_model=list[AgentPendingCsrOut])
def list_pending_csrs(
    status: Literal["pending", "delivered"] | None = None,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> list[dict]:
    """List the external-CA CSR queue (issue #36).

    Only meaningful when NETVISOR_CAPTURE_CA_MODE=external: the machine
    facing CSR endpoint then queues agent CSRs PENDING here instead of
    issuing — the operator retrieves them, signs each with their own
    PKI/HSM, and submits the certificate back through
    PUT /api/capture/agents/{cn}/certificate; the agent's next CSR retry
    receives it.

    Rows are sorted pending-first, then by CN (stable, like the agents
    list); ``status`` filters the lifecycle ("pending" | "delivered").
    401 without a valid JWT cookie — same audience as the manifest
    approval (deliberate PoC semantics: any logged-in user of the
    single-operator deployment may operate the queue).
    """
    return [csr_request_to_dict(row) for row in csr_queue.list_requests(db, status)]


@router.put(
    "/capture/agents/{cn}/certificate", response_model=AgentPendingCsrOut
)
def deliver_agent_certificate(
    cn: str,
    body: AgentCertDeliverRequest,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Deliver the operator-signed host certificate for a PENDING CSR
    (issue #36 — the ONLY write path binding an operator-issued
    certificate to the agent CN).

    Validations (400 on failure): parseable PEM certificate, subject CN
    equal to the path CN (no cross-host grant), public key equal to the
    queued CSR's public key (the operator signed THIS CSR). 404 when no
    CSR request exists for the CN. The chain itself is not verified —
    the operator's PKI owns issuance; the dialer enforces the trust
    anchor at TLS time. Re-delivery REPLACES the stored certificate
    (upsert, like manifest approval), so an agent that lost its key can
    be re-bound by signing the fresh CSR.

    A `agent_cert_delivered` audit row is appended with the operator's
    identity. Response: the updated queue row (status="delivered").
    """
    try:
        row = csr_queue.deliver_cert(
            db, cn, cert_pem=body.cert_pem, actor_user_id=current_user.id
        )
    except csr_queue.CsrQueueNotFound as exc:
        raise HTTPException(status_code=404, detail=exc.detail) from None
    except csr_queue.CsrQueueInvalid as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from None
    capture_audit.record_audit(
        db,
        "agent_cert_delivered",
        actor_user_id=current_user.id,
        agent_cn=cn,
        detail={"delivered_by": current_user.username},
    )
    db.commit()
    log.info(
        "Operator certificate delivered for CN=%s by user %s",
        cn,
        current_user.username,
    )
    return csr_request_to_dict(row)


# ── Mission API (owner-scoped, JWT cookie) ─────────────────────────────


def _task_to_dict(task) -> dict:
    return {
        "id": task.id,
        "agent_cn": task.agent_cn,
        "state": task.state,
        "filter_json": task.filter_json,
        "interfaces": task.interfaces,
        # Per-host detail persisted by the dialer (slice 4): the
        # mission_complete closing counters (packets, bytes, chunks_sent /
        # acked / dropped) and the mission_refuse code/detail.
        "detail": task.agent_stats,
    }


def _session_filename(db: DbSession, session_id: str | None) -> str | None:
    """The finalized session's ACTUAL display filename (with the
    date-dedupe suffix the finalizer may have appended), resolved live
    from the session row by one cheap primary-key lookup — the UI shows
    the final name without an extra API call. None while unfinalized;
    also None when the session row is gone (the mission's session_id
    linkage survives session deletion/retention by design)."""
    if not session_id:
        return None
    row = (
        db.query(SessionModel.filename)
        .filter(SessionModel.id == session_id)
        .first()
    )
    return row[0] if row else None


def mission_to_dict(mission: CaptureMission, db: DbSession) -> dict:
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
        # Slice 4: set once the mission finalized into its standard session
        # (the FE navigates mission -> session through it).
        "session_id": mission.session_id,
        # The finalized session's actual (dedupe-suffixed) filename —
        # one cheap PK lookup, only for finalized missions.
        "session_filename": _session_filename(db, mission.session_id),
        "tasks": [_task_to_dict(task) for task in mission.tasks],
    }


def _notify_dialer(notify, *args) -> None:
    """Fire-and-forget dialer notification: a dispatch failure must never
    fail an already-committed request (the dialer owns retries/reconnects)."""
    try:
        notify(*args)
    except Exception:
        log.exception("dialer notification failed (args: %s)", args)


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
    return mission_to_dict(mission, db)


@router.get("/capture/missions", response_model=list[MissionOut])
def list_missions(
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> list[dict]:
    """List the caller's own missions, newest first (decision #21)."""
    return [
        mission_to_dict(mission, db)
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
    return mission_to_dict(mission, db)


@router.post("/capture/missions/{mission_id}/stop", response_model=MissionOut)
def stop_mission(
    mission_id: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Request a mission stop (audit + dialer delivery; the agent's
    mission_status frames drive the actual state machine).

    404 own-only like the detail endpoint; 409 when the mission already
    reached a terminal state. Issue #21: a stranded aggregate (active
    state, every task already terminal) is force-settled by the service,
    so the response already carries the settled terminal state.
    """
    mission = mission_service.get_own_mission(db, mission_id, current_user.id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found")
    mission_service.stop_mission(db, mission, current_user)
    _notify_dialer(dialer.notify_mission_stop, mission.id)
    # Issue #21 tail (mirrors the dialer handlers' settle -> commit ->
    # finalize -> publish): when the stop force-settled a stranded
    # aggregate, finalize into the standard session and push the terminal
    # state onto the live feed immediately (an open SSE stream closes on
    # exactly this terminal status event instead of waiting for the
    # sweep). finalize_terminal_mission never raises and its
    # finalized_at-IS-NULL claim is idempotent; for a still-active
    # mission (the normal stop flow) the state check skips it entirely —
    # the mission state read here is post-commit (the session expires
    # objects on commit), so it reflects the settled aggregate.
    if mission.state in mission_service.TERMINAL_TASK_STATES:
        session_id = capture_lifecycle.finalize_terminal_mission(mission.id)
        mission_live.publish_status(
            mission.id,
            mission.state,
            f"session {session_id}" if session_id else None,
        )
        # The finalize stamped session_id in its OWN transaction; refresh
        # so the response body carries the linkage (the state read above
        # already un-expired the row as of pre-finalize).
        db.refresh(mission)
    log.info("Mission %s stop requested by user %s", mission.id, current_user.username)
    return mission_to_dict(mission, db)


@router.post(
    "/capture/missions/{mission_id}/stop/{agent_cn}", response_model=MissionOut
)
def stop_mission_task(
    mission_id: str,
    agent_cn: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> dict:
    """Per-host stop (issue #32): stop ONLY this host's task of the
    mission — the whole-mission stop endpoint above (STOP ALL) is
    unchanged and still flips EVERY non-terminal task.

    Owner-scoped exactly like stop_mission (404 for a foreign or missing
    mission, no existence leak); 404 when the mission has no task for
    agent_cn; 409 when THAT task is already terminal (an honest conflict
    — the stranded-aggregate force-settle stays whole-mission-only, and
    a terminal task needs no stop). Only the targeted task flips to the
    NV-internal "stopping" state and the dialer delivers mission_stop to
    only that agent (re-sent on reconnect like any "stopping" task); the
    agent's mission_status frames drive the actual transition.
    """
    mission = mission_service.get_own_mission(db, mission_id, current_user.id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found")
    mission_service.stop_mission_task(db, mission, agent_cn, current_user)
    _notify_dialer(dialer.notify_mission_stop_task, agent_cn, mission.id)
    # No finalize tail here (unlike stop_mission): flipping one task to
    # the non-terminal "stopping" state can never terminalize the
    # aggregate, and the mission state column is written ONLY by
    # settle_mission (recomputed from ALL tasks), so a terminal column
    # coexisting with a non-terminal task cannot exist here. The dialer
    # handlers run the shared settle -> finalize -> publish tail when the
    # agent's confirmation terminalizes the last task.
    log.info(
        "Mission %s stop requested for agent %s by user %s",
        mission.id,
        agent_cn,
        current_user.username,
    )
    return mission_to_dict(mission, db)


@router.get("/capture/missions/{mission_id}/stream")
def stream_mission_topology(
    mission_id: str,
    db: DbSession = Depends(get_db),
    current_user: User = Depends(require_auth),
) -> StreamingResponse:
    """SSE live topology stream for one mission (module docstring has the
    full event payload shapes).

    Owner-scoped exactly like the other mission endpoints: a foreign or
    missing mission answers 404 (no existence leak - decision #21). The
    connect-time drain folds any stored-but-unapplied chunks in first, so
    a server restart or an SSE reconnect serves the CURRENT full state;
    the stream then pushes deltas as further chunks are applied, status
    events on state changes, and closes cleanly after a final snapshot
    once the mission goes terminal.
    """
    mission = mission_service.get_own_mission(db, mission_id, current_user.id)
    if mission is None:
        raise HTTPException(status_code=404, detail="Mission not found")
    return StreamingResponse(
        mission_live.event_stream(mission.id),
        media_type="text/event-stream",
        headers={
            # Never cached, never buffered by nginx-style proxies.
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
