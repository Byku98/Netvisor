"""add capture_mission_tasks.stopped_by_user (user-stop provenance)

Marks the task rows whose terminal "stopped" state merely CONFIRMED a
USER-initiated stop (the task was in the NV-internal "stopping" state —
mission_service.stop_mission — when the agent's stopped frame arrived;
the dialer's stop-confirmation handlers set the flag at that flip).
compute_mission_state aggregates such a task as "completed", so a
mission the operator stopped reads as a finished capture; "stopped"
remains the aggregate for abnormal ends only (an agent reporting
stopped outside a user stop, e.g. SIGTERM/panic). The task's own state
stays the protocol-faithful "stopped" either way.

server_default 'false' backfills every existing task as "not user-stopped",
so historical stopped missions keep their "stopped" aggregate. (A boolean
literal, NOT '0': PostgreSQL rejects DEFAULT 0 on a BOOLEAN column —
issue #86. SQLite accepts both; existing installs are already stamped
past this revision, so only fresh upgrades see the new literal.)

Revision ID: e6f7a8b9c0d1
Revises: d4e5f6a7b8c9
Create Date: 2026-12-07 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e6f7a8b9c0d1'
down_revision: str | Sequence[str] | None = 'd4e5f6a7b8c9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'capture_mission_tasks',
        sa.Column(
            'stopped_by_user',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('false'),
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('capture_mission_tasks', 'stopped_by_user')
