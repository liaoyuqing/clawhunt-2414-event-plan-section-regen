# 活动方案分节重写：运营辅助任务表 + 活动方案草稿表
# revision identifiers, used by Alembic.
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '20261209_0001'
down_revision = None
branch_labels = None
depends_on = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')


def upgrade() -> None:
    op.create_table(
        'ops_job',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('org_id', sa.String(length=64), nullable=False),
        sa.Column('site_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False, server_default='system'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('staff_id', sa.String(length=64), nullable=False),
        sa.Column('feature_code', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('draft_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('parent_job_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('error_message', sa.String(length=512), nullable=True),
    )
    op.create_index('ix_ops_job_org_id', 'ops_job', ['org_id'])
    op.create_index('ix_ops_job_site_id', 'ops_job', ['site_id'])
    op.create_index('ix_ops_job_staff_id', 'ops_job', ['staff_id'])
    op.create_index('ix_ops_job_feature_code', 'ops_job', ['feature_code'])
    op.create_index('ix_ops_job_status', 'ops_job', ['status'])
    op.create_index('ix_ops_job_draft_id', 'ops_job', ['draft_id'])
    op.create_index('ix_ops_job_parent_job_id', 'ops_job', ['parent_job_id'])

    op.create_table(
        'ops_event_plan_draft',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('org_id', sa.String(length=64), nullable=False),
        sa.Column('site_id', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.String(length=64), nullable=False, server_default='system'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('job_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('parent_job_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('parent_draft_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('content', JSONB, nullable=False),
        sa.Column('regenerated_sections', JSONB, nullable=False),
        sa.Column('section_versions', JSONB, nullable=False),
        sa.Column('review_queue_item_id', sa.String(length=64), nullable=True),
    )
    op.create_index('ix_ops_event_plan_draft_org_id', 'ops_event_plan_draft', ['org_id'])
    op.create_index('ix_ops_event_plan_draft_site_id', 'ops_event_plan_draft', ['site_id'])
    op.create_index('ix_ops_event_plan_draft_job_id', 'ops_event_plan_draft', ['job_id'])
    op.create_index('ix_ops_event_plan_draft_parent_job_id', 'ops_event_plan_draft', ['parent_job_id'])
    op.create_index('ix_ops_event_plan_draft_parent_draft_id', 'ops_event_plan_draft', ['parent_draft_id'])
    op.create_index('ix_ops_event_plan_draft_status', 'ops_event_plan_draft', ['status'])


def downgrade() -> None:
    op.drop_table('ops_event_plan_draft')
    op.drop_table('ops_job')
