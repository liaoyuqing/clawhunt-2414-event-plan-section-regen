# 复核队列 outbox：草稿与待投递消息同事务落库，worker 轮询投递。
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '20261209_0008'
down_revision = '20261209_0007'
branch_labels = None
depends_on = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')


def upgrade() -> None:
    op.create_table(
        'review_outbox',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('org_id', sa.String(length=64), nullable=False),
        sa.Column('site_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False, server_default='system'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('draft_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('job_payload', JSONB, nullable=False),
        sa.Column('dispatched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.String(length=512), nullable=True),
        sa.UniqueConstraint('draft_id', name='uq_review_outbox_draft_id'),
    )
    op.create_index('ix_review_outbox_org_id', 'review_outbox', ['org_id'])
    op.create_index('ix_review_outbox_site_id', 'review_outbox', ['site_id'])
    op.create_index('ix_review_outbox_draft_id', 'review_outbox', ['draft_id'])
    op.create_index('ix_review_outbox_dispatched_at', 'review_outbox', ['dispatched_at'])
    op.create_index('ix_review_outbox_next_attempt_at', 'review_outbox', ['next_attempt_at'])


def downgrade() -> None:
    op.drop_table('review_outbox')