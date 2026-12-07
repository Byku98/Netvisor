"""Pydantic schemas for the capture-agent and mission endpoints.

The CSR schemas are consumed by Ansible-deployed agents (machine-facing,
design decision #10), the mission schemas by the browser UI. Both stay
snake_case (no camelCase aliases) — the mission shapes mirror the
database/protocol vocabulary from netvisor-agent/docs/PROTOCOL.md.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator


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
