"""add capture_chunks (durable mission chunk store, slice 3 milestone A)

One row per durably persisted agent chunk (PROTOCOL.md §4): the
(mission_id, agent_cn, seq) UNIQUE constraint is the idempotency anchor
that makes duplicate delivery (ack lost after NV processed the chunk)
and reconnect re-delivery no-ops. agent_cn is part of the anchor on
purpose — a mission spans several agent hosts and every host streams its
own independent seq namespace for the SAME mission_id.

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c9d0e1f2a3b4'
down_revision: str | Sequence[str] | None = 'b8c9d0e1f2a3'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'capture_chunks',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('mission_id', sa.String(length=36), nullable=False),
        sa.Column('agent_cn', sa.String(length=255), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ['mission_id'], ['capture_missions.id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'mission_id',
            'agent_cn',
            'seq',
            name='uq_capture_chunks_mission_agent_seq',
        ),
        # agent_cn deliberately NOT an FK: chunk provenance must survive
        # agent-row deletion (same rationale as the capture_audit columns).
    )
    op.create_index(
        op.f('ix_capture_chunks_mission_id'), 'capture_chunks', ['mission_id']
    )
    op.create_index(op.f('ix_capture_chunks_agent_cn'), 'capture_chunks', ['agent_cn'])
    op.create_index(
        op.f('ix_capture_chunks_received_at'), 'capture_chunks', ['received_at']
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_capture_chunks_received_at'), table_name='capture_chunks')
    op.drop_index(op.f('ix_capture_chunks_agent_cn'), table_name='capture_chunks')
    op.drop_index(op.f('ix_capture_chunks_mission_id'), table_name='capture_chunks')
    op.drop_table('capture_chunks')
