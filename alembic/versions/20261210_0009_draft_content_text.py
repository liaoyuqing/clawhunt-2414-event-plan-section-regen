'''给草稿增加原文文本列：字节保真的唯一基准。

Revision ID: 20261210_0009
Revises: 20261209_0008
'''
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261210_0009'
down_revision = '20261209_0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('ops_event_plan_draft', sa.Column('content_text', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('ops_event_plan_draft', 'content_text')
