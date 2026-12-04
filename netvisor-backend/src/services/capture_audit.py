"""Append-only audit trail for the live-capture feature.

capture_audit is APPEND-ONLY (design decision #13.7 / #14: every capture
trigger is audited; the mission record itself is the claim). This module
is the single write funnel: it offers ONLY record_audit() — no update or
delete helpers exist for this table anywhere in the codebase, and none
may be added. Audit rows reference missions/agents/users by plain string
identity (no FK) so they survive the deletion of what they reference.
"""

from sqlalchemy.orm import Session as DbSession

from src.db.models import CaptureAudit


def record_audit(
    db: DbSession,
    action: str,
    *,
    actor_user_id: str | None = None,
    mission_id: str | None = None,
    agent_cn: str | None = None,
    detail: dict | None = None,
) -> CaptureAudit:
    """Append one audit row. Commit is the caller's responsibility."""
    row = CaptureAudit(
        action=action,
        actor_user_id=actor_user_id,
        mission_id=mission_id,
        agent_cn=agent_cn,
        detail=detail,
    )
    db.add(row)
    return row
