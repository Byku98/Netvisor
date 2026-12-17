"""SQLAlchemy ORM models for NetVisor."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    """Local or Google-linked user account."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    # null for Google-only users
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    google_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    # Relationships
    sessions: Mapped[list["Session"]] = relationship(back_populates="user")


class Session(Base):
    """One row per uploaded PCAP file.

    Topology data is stored as a JSON file on disk (topology_json_path).
    Packet drill-down reads directly from the PCAP file via tshark.
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Anonymous session tracking via cookie
    cookie_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    filename: Mapped[str] = mapped_column(Text, nullable=False)
    # Single-file sessions: plain SHA256 (64 hex chars). Multi-file merged
    # sessions: comma-joined SORTED individual SHA256s (129-1299+ chars) —
    # length-unbounded so a future external-DB port can't truncate/fail.
    file_checksum: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    # Multi-file uploads: [{name, checksum}, ...] in upload order (name =
    # possibly-renamed display name sent by the FE). NULL for legacy rows.
    source_files: Mapped[list[dict] | None] = mapped_column(JSON, nullable=True)
    # Live-capture provenance (slice 4): populated ONLY for sessions created
    # by mission finalization — {mission_id, reason, owner, agents, filters,
    # counters, finalized_at}. NULL for every uploaded session (zero impact
    # on the upload path). Deliberately NOT part of the TopologyResponse /
    # SessionListItem schemas (frontend types stay untouched); the FE branch
    # may expose it later (noted in the api-contract).
    capture_meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    pcap_path: Mapped[str] = mapped_column(Text, nullable=False)
    topology_json_path: Mapped[str] = mapped_column(Text, nullable=False, default="")

    total_packets: Mapped[int] = mapped_column(Integer, default=0)
    total_bytes: Mapped[int] = mapped_column(Integer, default=0)
    unique_hosts: Mapped[int] = mapped_column(Integer, default=0)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    # Relationships
    user: Mapped["User | None"] = relationship(back_populates="sessions")


class UserLlmKey(Base):
    """Per-user personal LLM API key (BYO), encrypted at rest with Fernet."""

    __tablename__ = "user_llm_keys"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="openai")
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    api_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    # User-provided $ per million input/output tokens — for cost estimates.
    price_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_out: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class AiUsage(Base):
    """One row per successful LLM call — 15-min sliding window rate limiting
    for enterprise-key calls + usage stats for the AI settings page.
    Personal-key calls are logged too but never rate-limited."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    # Richer usage accounting (model used + split tokens + estimated cost).
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Chat attribution (nullable: rows written before chats existed / migration).
    chat_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)


class AiChat(Base):
    """One named AI conversation within a session (multi-chat per session)."""

    __tablename__ = "ai_chats"
    __table_args__ = (
        Index("ix_ai_chats_user_session_created", "user_id", "session_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    # Nullable — UI falls back to a default title when unset.
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AiChatMessage(Base):
    """One persisted chat message (user question or assistant answer)."""

    __tablename__ = "ai_chat_messages"
    __table_args__ = (
        Index("ix_ai_chat_messages_user_session_created", "user_id", "session_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_chats.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user | assistant
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CaptureAgent(Base):
    """One registered capture agent (live capture, Branch 2).

    cert CN = host identity (primary key). capabilities mirrors the
    protocol hello's capability sheet (interfaces with IPs/MTU, listening
    ports — PROTOCOL.md §2). approved_manifest holds the ports/interfaces
    allowlist the deployment approved for this host (PROTOCOL.md §9 shape);
    missions may only use what it allows.
    """

    __tablename__ = "capture_agents"

    cn: Mapped[str] = mapped_column(String(255), primary_key=True)
    display_hostname: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    capabilities: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # unknown = issued cert but never connected; online/offline = connection
    # state as seen by the mission service.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    approved_manifest: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Where the agent listens for NV dial-ins (declared at CSR time /
    # hello). NV is always the dialer (decision #11).
    listen_addr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    listen_port: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CaptureCsrRequest(Base):
    """One external-CA CSR request (issue #36, external-CA mode).

    In external-CA mode (NETVISOR_CAPTURE_CA_MODE=external) the
    machine-facing CSR endpoint does NOT issue: each agent CSR lands
    here as a PENDING request, the operator signs it with their own
    PKI/HSM and submits the signed certificate back (PUT
    /api/capture/agents/{cn}/certificate); the agent's next CSR retry
    receives the operator-signed certificate. Auto-CA mode (default)
    never touches this table.

    One row per agent CN (upsert — mirrors the agent registry). When the
    operator has delivered a certificate the row is bound to the
    original CSR's public key (public_key_sha256): a retry presenting a
    DIFFERENT key never receives that certificate (409 — the operator
    re-delivers explicitly).

    delivered_by is a plain string (no FK, like the audit columns): the
    row's history must survive whatever it references; the authoritative
    operator provenance is the `agent_cert_delivered` audit row.
    """

    __tablename__ = "capture_csr_requests"

    cn: Mapped[str] = mapped_column(String(255), primary_key=True)
    csr_pem: Mapped[str] = mapped_column(Text, nullable=False)
    # sha256 (hex) over the CSR public key's DER SPKI — the CSR-to-cert
    # binding checked on every retry/delivery (never re-parsing stored
    # PEMs for it).
    public_key_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    listen_addr: Mapped[str | None] = mapped_column(String(255), nullable=True)
    listen_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # pending = waiting for the operator; delivered = cert submitted.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    cert_pem: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class CaptureMission(Base):
    """One live-capture mission spanning N agent hosts.

    Decision #14: there is NO separate claim/booking entity — the mission
    record IS the claim (mandatory reason, timestamps, per-host tasks).
    Decision #21: strict per-user ownership — users see/control only their
    own missions, so owner_user_id is NOT NULL on purpose (owner comes from
    the JWT, never typed); users are never deleted in this app, hence a
    plain FK (no ondelete) that would restrict rather than null out.
    """

    __tablename__ = "capture_missions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    # pending -> running -> completed | stopped | orphaned | failed
    # (mirrors the protocol mission_status states).
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", index=True
    )
    # Requested window/duration. window_start NULL = start immediately
    # (protocol: "" = now); window_end is the hard end when set.
    window_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    window_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    requested_duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Sum of uncompressed pcap bytes acked from all tasks of this mission
    # (protocol: the size-cap metric).
    bundled_bytes: Mapped[int] = mapped_column(Integer, default=0)

    # Finalization (slice 4): the STANDARD session (sessions.id, plain
    # string on purpose — no FK — so the linkage survives session
    # deletion/retention exactly like the audit columns) the mission's
    # chunks were merged into. Set atomically with finalized_at by the
    # guarded finalize claim; NULL = not finalized yet. The pair is the
    # idempotency anchor: a repeat mission_complete / orphan sweep /
    # finalize retry can never create a second session.
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    finalized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    tasks: Mapped[list["CaptureMissionTask"]] = relationship(
        back_populates="mission", cascade="all, delete-orphan"
    )


class CaptureMissionTask(Base):
    """Per-host task of a mission: one agent, one filter, one interface set.

    filter_json has the exact shape the agent accepts (PROTOCOL.md §8):
    {"proto": "tcp"|"udp"|"any", "ports": [...], "hosts": [...],
    "capture_all": bool}. v1.14.3 deviation: capture_all is DERIVED from
    an empty ports list (empty ports = all traffic, manifest-gated), so
    the stored filter is always self-describing.
    """

    __tablename__ = "capture_mission_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("capture_missions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_cn: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("capture_agents.cn"),
        nullable=False,
        index=True,
    )
    filter_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    interfaces: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Per-task state; mirrors the protocol mission_status states for this
    # host (the mission's state aggregates its tasks).
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # Agent-reported per-host detail, persisted by the dialer (slice 4) and
    # served through MissionTaskOut.detail: the mission_complete closing
    # counters (packets, bytes, chunks_sent/acked/dropped per PROTOCOL.md
    # §3) and the mission_refuse code/detail. NULL until the agent reports
    # something; merged per event (complete counters overwrite the refuse
    # stub of the same task).
    agent_stats: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # True when the agent's terminal "stopped" confirmation answered a
    # USER-initiated stop: the task was in the NV-internal "stopping"
    # state (mission_service.stop_mission -> the dialer's mission_stop
    # delivery) when the agent's stopped frame arrived, and the dialer's
    # stop-confirmation handlers set this at that flip. compute_mission_state
    # aggregates such a task as "completed" (the operator ended the capture
    # on purpose — a finished capture, not an abnormal end); the aggregate
    # stays "stopped" for abnormal ends only (an agent reporting stopped
    # OUTSIDE a user stop, e.g. SIGTERM/panic). The task's own state stays
    # the protocol-faithful "stopped" either way.
    stopped_by_user: Mapped[bool] = mapped_column(
        # 'false', NOT '0': a Boolean server_default of '0' is invalid DDL on
        # PostgreSQL (DatatypeMismatch) — reachable via a create_all-before-
        # alembic path (issue #86). SQLite accepts both literals.
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    mission: Mapped["CaptureMission"] = relationship(back_populates="tasks")


class CaptureChunk(Base):
    """One durably persisted mission chunk (live capture, slice 3).

    Written by the dialer's chunk path (PROTOCOL.md section 4) BEFORE the
    chunk_ack goes out (decision #16, ack-then-delete: the agent frees the
    chunk on ack, so acking anything not yet durable would lose capture
    data on the retry boundary). milestone A stores the raw gzipped
    classic-pcap bytes; milestone B merges them per mission.

    Idempotency anchor: UNIQUE (mission_id, agent_cn, seq) — deliberately
    NOT (mission_id, seq) alone. A mission may span several agent hosts
    (one CaptureMissionTask each) and every host streams its own
    independent seq namespace for the SAME mission_id (PROTOCOL.md §4:
    seq increments "per mission" as each agent counts it; missions are
    independent streams). A bare (mission_id, seq) anchor would make host
    B's seq 0 a "duplicate" of host A's and silently drop its capture.

    agent_cn is the DELIVERING agent's cert CN (who actually captured the
    bytes) and a plain string, not an FK — chunk provenance must survive
    agent-row deletion, same rationale as the capture_audit columns.
    """

    __tablename__ = "capture_chunks"
    __table_args__ = (
        UniqueConstraint(
            "mission_id",
            "agent_cn",
            "seq",
            name="uq_capture_chunks_mission_agent_seq",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("capture_missions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_cn: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    # Compressed (gzipped) payload size as delivered on the wire. The
    # protocol size-cap metric counts UNCOMPRESSED pcap bytes
    # (capture_missions.bundled_bytes) — milestone B fills that in when it
    # decompresses; storing gzip bytes here keeps both meanings apart.
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # sha256 of the exact delivered bytes: duplicate detection + integrity.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Milestone B (live topology): 0 = stored only (merge pending),
    # 1 = folded into the mission's merged growing graph. The apply loop
    # applies chunks strictly by seq per (mission, agent) and flips this
    # marker in the SAME transaction that bumps the mission's
    # bundled_bytes — a re-scan (next chunk, SSE reconnect drain, restart
    # recovery) therefore never double-applies a chunk.
    applied: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )


class CaptureAudit(Base):
    """APPEND-ONLY audit trail for the live-capture feature.

    Invariant: no update or delete path exists anywhere in code — rows are
    written once and never modified (design decision #4/#13.7: every
    capture trigger is audited, dual audit with the agent's host syslog).
    mission_id/agent_cn/actor_user_id are plain strings, deliberately NOT
    foreign keys: audit rows must survive the deletion of whatever they
    reference. detail is free-form JSON (filters, refusal codes, ...).
    """

    __tablename__ = "capture_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    # NULL for machine events (agent connections, watchdog trips).
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    mission_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    agent_cn: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)