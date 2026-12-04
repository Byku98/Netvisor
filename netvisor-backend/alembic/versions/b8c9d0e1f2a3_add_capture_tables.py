"""add capture tables (agents, missions, mission tasks, audit)

Live capture Branch 2 (mission service) foundation: agent registry,
missions, per-host mission tasks and the append-only capture audit trail.

Revision ID: b8c9d0e1f2a3
Revises: b7c8d9e0f1a2
Create Date: 2026-12-04 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b8c9d0e1f2a3'
down_revision: str | Sequence[str] | None = 'b7c8d9e0f1a2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'capture_agents',
        sa.Column('cn', sa.String(length=255), nullable=False),
        sa.Column('display_hostname', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('capabilities', sa.JSON(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('approved_manifest', sa.JSON(), nullable=True),
        sa.Column('listen_addr', sa.String(length=255), nullable=True),
        sa.Column('listen_port', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('cn'),
    )
    op.create_table(
        'capture_missions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('owner_user_id', sa.String(length=36), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('state', sa.String(length=16), nullable=False),
        sa.Column('window_start', sa.DateTime(timezone=True), nullable=True),
        sa.Column('window_end', sa.DateTime(timezone=True), nullable=True),
        sa.Column('requested_duration_sec', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('bundled_bytes', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['owner_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_capture_missions_owner_user_id'),
        'capture_missions',
        ['owner_user_id'],
    )
    op.create_index(op.f('ix_capture_missions_state'), 'capture_missions', ['state'])
    op.create_table(
        'capture_mission_tasks',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('mission_id', sa.String(length=36), nullable=False),
        sa.Column('agent_cn', sa.String(length=255), nullable=False),
        sa.Column('filter_json', sa.JSON(), nullable=False),
        sa.Column('interfaces', sa.JSON(), nullable=True),
        sa.Column('state', sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(['mission_id'], ['capture_missions.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['agent_cn'], ['capture_agents.cn']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_capture_mission_tasks_mission_id'),
        'capture_mission_tasks',
        ['mission_id'],
    )
    op.create_index(
        op.f('ix_capture_mission_tasks_agent_cn'),
        'capture_mission_tasks',
        ['agent_cn'],
    )
    op.create_table(
        'capture_audit',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('actor_user_id', sa.String(length=36), nullable=True),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('mission_id', sa.String(length=36), nullable=True),
        sa.Column('agent_cn', sa.String(length=255), nullable=True),
        sa.Column('detail', sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        # APPEND-ONLY table: no update/delete paths in code. mission_id /
        # agent_cn / actor_user_id are plain strings (no FK) on purpose —
        # audit rows must survive deletion of what they reference.
    )
    op.create_index(op.f('ix_capture_audit_ts'), 'capture_audit', ['ts'])
    op.create_index(
        op.f('ix_capture_audit_actor_user_id'), 'capture_audit', ['actor_user_id']
    )
    op.create_index(op.f('ix_capture_audit_mission_id'), 'capture_audit', ['mission_id'])
    op.create_index(op.f('ix_capture_audit_agent_cn'), 'capture_audit', ['agent_cn'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_capture_audit_agent_cn'), table_name='capture_audit')
    op.drop_index(op.f('ix_capture_audit_mission_id'), table_name='capture_audit')
    op.drop_index(op.f('ix_capture_audit_actor_user_id'), table_name='capture_audit')
    op.drop_index(op.f('ix_capture_audit_ts'), table_name='capture_audit')
    op.drop_table('capture_audit')
    op.drop_index(op.f('ix_capture_mission_tasks_agent_cn'), table_name='capture_mission_tasks')
    op.drop_index(op.f('ix_capture_mission_tasks_mission_id'), table_name='capture_mission_tasks')
    op.drop_table('capture_mission_tasks')
    op.drop_index(op.f('ix_capture_missions_state'), table_name='capture_missions')
    op.drop_index(op.f('ix_capture_missions_owner_user_id'), table_name='capture_missions')
    op.drop_table('capture_missions')
    op.drop_table('capture_agents')
