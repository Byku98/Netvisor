"""add capture_csr_requests (external-CA mode CSR queue, issue #36)

External-CA mode (NETVISOR_CAPTURE_CA_MODE=external) reroutes the
machine-facing CSR endpoint: agent CSRs are no longer signed by NV —
each request lands here as a PENDING row for the operator (who signs it
with their own PKI/HSM and submits the signed certificate back through
PUT /api/capture/agents/{cn}/certificate). One row per agent CN (the
agent registry's own upsert semantics); the CSR-to-certificate binding
is the CSR public key's SPKI sha256.

AUTO-CA mode (the default) never reads or writes this table.

Revision ID: a3b4c5d6e7f8
Revises: e6f7a8b9c0d1
Create Date: 2026-12-17 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a3b4c5d6e7f8'
down_revision: str | Sequence[str] | None = 'e6f7a8b9c0d1'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'capture_csr_requests',
        sa.Column('cn', sa.String(length=255), nullable=False),
        sa.Column('csr_pem', sa.Text(), nullable=False),
        sa.Column('public_key_sha256', sa.String(length=64), nullable=False),
        sa.Column('listen_addr', sa.String(length=255), nullable=True),
        sa.Column('listen_port', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('cert_pem', sa.Text(), nullable=True),
        sa.Column('requested_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('delivered_by', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('cn'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('capture_csr_requests')
