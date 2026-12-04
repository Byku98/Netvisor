"""Agent registry — DB-backed registry of known capture agents.

The registry row is keyed by the agent certificate's CN (= host identity).
Rows are created when a CSR is issued (upsert) and enriched when a
connection's hello arrives (capability sheet refresh — called by the
connection handler in a later slice). status tracks what the mission
service has SEEN: unknown = cert issued but agent never connected,
online/offline = connection bookkeeping.
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session as DbSession

from src.db.models import CaptureAgent


def upsert_agent(
    db: DbSession,
    cn: str,
    *,
    display_hostname: str | None = None,
    listen_addr: str | None = None,
    listen_port: int | None = None,
) -> CaptureAgent:
    """Create or update an agent row (CSR issuance path; never duplicates).

    None arguments leave the existing value untouched.
    """
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        agent = CaptureAgent(cn=cn, status="unknown")
        db.add(agent)
    if display_hostname is not None:
        agent.display_hostname = display_hostname
    if listen_addr is not None:
        agent.listen_addr = listen_addr
    if listen_port is not None:
        agent.listen_port = listen_port
    # SessionLocal runs with autoflush=False: flush so the row is visible
    # to the registry's own follow-up queries (e.g. set_capability_sheet
    # called right after upsert within the same transaction).
    db.flush()
    return agent


def set_capability_sheet(
    db: DbSession, cn: str, capabilities: dict
) -> CaptureAgent | None:
    """Store/refresh the capability sheet from a hello frame.

    Shape mirrors PROTOCOL.md §2 hello capabilities: {protocol, agent_id,
    generated_at, interfaces: [{name, ifindex, mtu, oper_state, ips}],
    listeners: [{proto, port}]}. A hello proves liveness, so last_seen is
    refreshed too (status untouched — mark_online owns it).
    """
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        return None
    agent.capabilities = capabilities
    agent.last_seen_at = datetime.now(UTC)
    return agent


def mark_online(db: DbSession, cn: str) -> CaptureAgent | None:
    """Mark an agent online and refresh last_seen (connection attached)."""
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        return None
    agent.status = "online"
    agent.last_seen_at = datetime.now(UTC)
    return agent


def mark_offline(db: DbSession, cn: str) -> CaptureAgent | None:
    """Mark an agent offline (connection lost). last_seen keeps the last
    time we actually heard from it."""
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        return None
    agent.status = "offline"
    return agent


def refresh_last_seen(db: DbSession, cn: str) -> CaptureAgent | None:
    """Touch last_seen only (ping/pong or any received frame — PROTOCOL.md §2)."""
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()
    if agent is None:
        return None
    agent.last_seen_at = datetime.now(UTC)
    return agent


def get_agent(db: DbSession, cn: str) -> CaptureAgent | None:
    return db.query(CaptureAgent).filter(CaptureAgent.cn == cn).first()


def list_agents(db: DbSession) -> list[CaptureAgent]:
    """All registered agents, newest first."""
    return (
        db.query(CaptureAgent)
        .order_by(CaptureAgent.created_at.desc())
        .all()
    )
