"""add capture finalize columns (mission finalization, slice 4)

- capture_missions.session_id: the STANDARD session the mission's chunks
  were merged into (plain string, no FK — the linkage must survive session
  deletion/retention like the audit columns). Together with finalized_at it
  is the idempotency anchor of finalization: a repeat mission_complete /
  orphan sweep / finalize retry can never create a second session.
- capture_missions.finalized_at: set atomically with session_id by the
  guarded finalize claim (NULL = not finalized yet).
- capture_mission_tasks.agent_stats: agent-reported per-host closing
  counters (mission_complete: packets, bytes, chunks_sent/acked/dropped,
  PROTOCOL.md §3) and refusal code/detail (mission_refuse) — queryable via
  MissionTaskOut.detail for the UI.
- sessions.capture_meta: live-capture provenance for mission-finalized
  sessions only (mission id, reason, owner, agent hosts, filters,
  counters). NULL for uploads; not part of any response schema yet.

Revision ID: d4e5f6a7b8c9
Revises: d0e1f2a3b4c5
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd4e5f6a7b8c9'
down_revision: str | Sequence[str] | None = 'd0e1f2a3b4c5'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'capture_missions',
        sa.Column('session_id', sa.String(length=36), nullable=True),
    )
    op.create_index(
        op.f('ix_capture_missions_session_id'),
        'capture_missions',
        ['session_id'],
    )
    op.add_column(
        'capture_missions',
        sa.Column('finalized_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'capture_mission_tasks',
        sa.Column('agent_stats', sa.JSON(), nullable=True),
    )
    op.add_column(
        'sessions',
        sa.Column('capture_meta', sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('sessions', 'capture_meta')
    op.drop_column('capture_mission_tasks', 'agent_stats')
    op.drop_column('capture_missions', 'finalized_at')
    op.drop_index(op.f('ix_capture_missions_session_id'), table_name='capture_missions')
    op.drop_column('capture_missions', 'session_id')
