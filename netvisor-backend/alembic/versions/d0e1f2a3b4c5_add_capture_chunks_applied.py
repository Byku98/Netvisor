"""add capture_chunks.applied (live-topology apply marker, slice 3 milestone B)

Milestone B merges stored chunks into the mission's ONE growing live
topology, strictly by seq per (mission, agent) (PROTOCOL.md §4). The
`applied` flag is the idempotency anchor of that apply loop: a chunk is
folded into the merged graph exactly once, so a re-scan (next chunk,
SSE reconnect drain, server restart recovery) never double-counts
packets. 0 = stored only (merge pending), 1 = folded in.

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd0e1f2a3b4c5'
down_revision: str | Sequence[str] | None = 'c9d0e1f2a3b4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # server_default '0' backfills every already-stored chunk as "not yet
    # applied", so an upgrade mid-mission makes the apply loop re-merge
    # the whole stored prefix — deterministic recovery, no data loss.
    op.add_column(
        'capture_chunks',
        sa.Column(
            'applied',
            sa.Integer(),
            nullable=False,
            server_default=sa.text('0'),
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('capture_chunks', 'applied')
