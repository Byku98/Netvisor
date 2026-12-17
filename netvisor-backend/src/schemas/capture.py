"""Pydantic schemas for the capture-agent and mission endpoints.

The CSR schemas are consumed by Ansible-deployed agents (machine-facing,
design decision #10), the mission schemas by the browser UI. Both stay
snake_case (no camelCase aliases) — the mission shapes mirror the
database/protocol vocabulary from netvisor-agent/docs/PROTOCOL.md.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator


class AgentCsrRequest(BaseModel):
    """Body of POST /api/agents/csr.

    csr_pem: PEM-encoded PKCS#10 CSR generated ON the agent host (the
    private key never leaves the host — design decision #10). The optional
    listen address/port is the agent's dial-in endpoint as declared at
    deploy time, stored in the agent registry.
    """

    csr_pem: str
    listen_addr: str | None = None
    listen_port: int | None = None


class AgentCsrResponse(BaseModel):
    """Issued host client certificate (PEM), signed by the capture CA."""

    cert_pem: str


class AgentCsrPendingResponse(BaseModel):
    """Body of the 202 answer when the CSR is queued PENDING.

    External-CA mode (issue #36) never issues: the operator signs the
    CSR with their own PKI and submits the certificate back; the agent
    retries the identical CSR and receives the certificate on the next
    POST /api/agents/csr.
    """

    pending: bool = True
    cn: str


class AgentPendingCsrOut(BaseModel):
    """One external-CA CSR request (GET /api/capture/agents/pending-csrs,
    PUT /api/capture/agents/{cn}/certificate response).

    ``status`` is the request lifecycle: "pending" (waiting for the
    operator) or "delivered" (cert submitted; the agent receives it on
    its next CSR retry). ``cert_pem`` is the operator-signed certificate
    once delivered. csr_pem/cert_pem are PUBLIC material only — no
    private keys are ever stored or served here.
    """

    cn: str
    csr_pem: str
    listen_addr: str | None = None
    listen_port: int | None = None
    requested_at: datetime
    status: str
    cert_pem: str | None = None
    delivered_at: datetime | None = None


class AgentCertDeliverRequest(BaseModel):
    """Body of PUT /api/capture/agents/{cn}/certificate.

    cert_pem: the operator-signed host certificate for the PENDING CSR
    of that CN (signed with the operator's own PKI/HSM — never by NV).
    extra="forbid" so a typo'd key fails loudly instead of silently
    storing nothing.
    """

    model_config = ConfigDict(extra="forbid")

    cert_pem: str


# ── Mission API (browser-facing, owner-scoped via JWT — decision #21) ──


class MissionFilter(BaseModel):
    """Structured capture filter, exact agent shape (PROTOCOL.md §8).

    Semantics: match = proto AND (ports empty OR sport/dport in ports)
    AND (hosts empty OR src/dst in hosts). v1.14.3 deviation (user
    decision 2026-12-07): the UI no longer sends a capture-all checkbox —
    capture_all is DERIVED NV-side from an empty ports list (empty ports
    = no port filter = all traffic, gated by the agent's
    allow_unfiltered_capture manifest flag, PROTOCOL.md §9).
    """

    proto: Literal["tcp", "udp", "any"] = "any"
    ports: list[int] | None = None
    hosts: list[str] | None = None
    capture_all: bool = False


class MissionTaskIn(BaseModel):
    """One per-host task of a create-mission request (one agent host).

    interfaces=null (empty selection) means ALL approved interfaces —
    the agent resolves them from its allowlist manifest (v1.14.3
    deviation, user decision 2026-12-07); it is not a refusal.
    """

    agent_cn: str
    interfaces: list[str] | None = None
    filter: MissionFilter


class MissionCreateRequest(BaseModel):
    """Body of POST /api/capture/missions (decision #14: the mission
    record IS the claim — the reason is mandatory, the owner comes from
    the JWT and is therefore never part of the body)."""

    reason: str
    duration_sec: int | None = None
    tasks: list[MissionTaskIn]

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        # Whitespace-only reasons are rejected by the service with a 400
        # (stripping here keeps the stored value clean either way).
        return value.strip()

    @field_validator("tasks")
    @classmethod
    def _at_least_one_task(cls, value: list[MissionTaskIn]) -> list[MissionTaskIn]:
        if not value:
            raise ValueError("tasks must contain at least one agent task")
        return value


class PreFlightIssue(BaseModel):
    """One per-host failure of the create-mission pre-flight (issue #16,
    frozen decision #6 — the HARD BLOCK at create).

    When any task fails the pre-flight, POST /api/capture/missions
    answers 400 with a LIST of these as the error detail (mission-level
    failures such as an empty reason, a bad duration, duplicate CNs or
    the hosts cap keep plain string details), so the UI can show exactly
    which host is not ready and why. `reason` mirrors the per-task
    validation messages (unknown agent, no listen endpoint, no approved
    manifest, port not approved, unfiltered capture not allowed, bad
    host/interface) plus "agent not online (status: ...)".
    """

    agent_cn: str
    reason: str


class MissionTaskOut(BaseModel):
    """Per-host task as returned by the mission API.

    detail carries the agent-reported per-host record the dialer persists
    (slice 4): the mission_complete closing counters (packets, bytes,
    chunks_sent/acked/dropped per PROTOCOL.md §3) and/or the mission_refuse
    code/detail. null until the agent reports something.
    """

    id: int
    agent_cn: str
    state: str
    filter_json: dict
    interfaces: list[str] | None = None
    detail: dict | None = None


class MissionOut(BaseModel):
    """One mission as returned by the mission API (create/list/detail/stop)."""

    id: str
    reason: str
    state: str
    created_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    requested_duration_sec: int | None = None
    bundled_bytes: int = 0
    # Slice 4: id of the standard session the mission finalized into
    # (null until then — finalization creates it through the regular
    # session pipeline once every task is terminal).
    session_id: str | None = None
    # The finalized session's ACTUAL display filename (including the
    # date-dedupe suffix the finalizer may have appended), resolved from
    # the session row whenever session_id is set — the UI shows the final
    # name without an extra API call. null until finalized (and after a
    # session deletion/retention, which the mission linkage survives).
    session_filename: str | None = None
    tasks: list[MissionTaskOut] = []


# ── Agent manifest approval (browser-facing, JWT cookie) ────────────────

# Sane size caps: a real deployment approves a handful of ports/interfaces;
# huge lists indicate a malformed request, not a legitimate allowlist.
_MAX_APPROVED_PORTS = 64
_MAX_APPROVED_INTERFACES = 32
_MAX_MANIFEST_NOTES_LEN = 500


class AgentManifestRequest(BaseModel):
    """Body of PUT /api/capture/agents/{cn}/manifest.

    The shape mirrors the allowlist manifest the mission validation
    consumes (mission_service._validate_task / _validate_filter):
    approved_ports MUST be integers — the check is plain Python
    membership (`port not in approved_ports`) against the task filter's
    int ports, so string entries would silently never match — and
    allow_unfiltered_capture is read truthily. Validation mirrors the
    agent's own allowlist loader (netvisor-agent/internal/allowlist
    Validate()): ports in 1-65535, no duplicates, lists sorted for
    canonical storage; interface names non-empty, no duplicates.

    allow_unfiltered_capture is deliberately NOT part of the request
    body: approval always stores False (the agent-side default) —
    unfiltered capture stays a deploy-time decision, never an API
    side effect. extra="forbid" so a typo'd key (e.g. "approved_port")
    fails loudly instead of silently approving an empty allowlist.
    """

    model_config = ConfigDict(extra="forbid")

    approved_ports: list[int] = []
    approved_interfaces: list[str] = []
    notes: str | None = None

    @field_validator("approved_ports")
    @classmethod
    def _validate_ports(cls, value: list[int]) -> list[int]:
        if len(value) > _MAX_APPROVED_PORTS:
            raise ValueError(f"at most {_MAX_APPROVED_PORTS} approved ports")
        for port in value:
            if not 1 <= port <= 65535:
                raise ValueError(f"approved port {port} out of range 1-65535")
        if len(set(value)) != len(value):
            raise ValueError("duplicate approved port")
        return sorted(value)

    @field_validator("approved_interfaces")
    @classmethod
    def _validate_interfaces(cls, value: list[str]) -> list[str]:
        if len(value) > _MAX_APPROVED_INTERFACES:
            raise ValueError(
                f"at most {_MAX_APPROVED_INTERFACES} approved interfaces"
            )
        cleaned = [name.strip() for name in value]
        for name in cleaned:
            if not name:
                raise ValueError("approved interface name must not be empty")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("duplicate approved interface")
        return sorted(cleaned)

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > _MAX_MANIFEST_NOTES_LEN:
            raise ValueError(f"notes must be at most {_MAX_MANIFEST_NOTES_LEN} chars")
        return cleaned


class CaptureAgentOut(BaseModel):
    """One registered capture agent as returned by GET /api/capture/agents
    (FE capture page — mirror: netvisor-frontend/src/types/capture.types.ts).

    ``status`` is the registry's own connection state (the dialer marks
    agents online/offline via agent_registry.mark_online/mark_offline) —
    never recomputed here. ``capabilities`` mirrors the last hello frame's
    capability sheet (PROTOCOL.md §2) or null for an agent that never
    connected; ``approved_manifest`` is the stored allowlist (§9) or null.
    """

    cn: str
    display_hostname: str | None = None
    status: str  # "unknown" | "online" | "offline"
    last_seen_at: datetime | None = None
    listen_addr: str | None = None
    listen_port: int | None = None
    capabilities: dict | None = None
    approved_manifest: dict | None = None
