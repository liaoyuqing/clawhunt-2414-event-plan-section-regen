# 签名一次性记录表：跨实例重放保护（ops_signature_nonce）
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261209_0003'
down_revision = '20261209_0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'ops_signature_nonce',
        sa.Column('signature', sa.String(length=64), primary_key=True),
        sa.Column('operator_id', sa.String(length=32), nullable=False),
        sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_ops_signature_nonce_operator_id', 'ops_signature_nonce', ['operator_id'])
    op.create_index('ix_ops_signature_nonce_seen_at', 'ops_signature_nonce', ['seen_at'])


def downgrade() -> None:
    op.drop_table('ops_signature_nonce')
