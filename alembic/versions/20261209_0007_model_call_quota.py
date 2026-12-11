# 每日生成配额落库：model_call_quota(day, operator_id, used)
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261209_0007'
down_revision = '20261209_0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'model_call_quota',
        sa.Column('day', sa.Date(), primary_key=True),
        sa.Column('operator_id', sa.String(length=64), primary_key=True),
        sa.Column('used', sa.Integer(), nullable=False, server_default='0'),
        sa.CheckConstraint('used >= 0', name='ck_model_call_quota_used_nonnegative'),
    )


def downgrade() -> None:
    op.drop_table('model_call_quota')
