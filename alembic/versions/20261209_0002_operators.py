# 操作人白名单表：真实身份校验所需（operators）
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261209_0002'
down_revision = '20261209_0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'operators',
        sa.Column('operator_id', sa.String(length=32), primary_key=True),
        sa.Column('display_name', sa.String(length=100), nullable=False),
        sa.Column('role', sa.String(length=32), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('org_id', sa.String(length=64), nullable=False),
        sa.Column('site_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False, server_default='system'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_operators_org_id', 'operators', ['org_id'])
    op.create_index('ix_operators_site_id', 'operators', ['site_id'])


def downgrade() -> None:
    op.drop_table('operators')
