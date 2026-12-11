'''给草稿增加 instruction 列，并在数据库层限制 200 字。

Revision ID: 20261210_0010
Revises: 20261210_0009
'''
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261210_0010'
down_revision = '20261210_0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('ops_event_plan_draft') as batch_op:
        batch_op.add_column(sa.Column('instruction', sa.String(200), nullable=False, server_default=''))
        batch_op.create_check_constraint(
            'ck_ops_event_plan_draft_instruction_len', 'length(instruction) <= 200'
        )


def downgrade() -> None:
    with op.batch_alter_table('ops_event_plan_draft') as batch_op:
        batch_op.drop_constraint('ck_ops_event_plan_draft_instruction_len', type_='check')
        batch_op.drop_column('instruction')
