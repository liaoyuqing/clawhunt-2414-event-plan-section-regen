'''活动方案草稿表：分节重写产出新草稿（status=pending_review），原草稿一行都不改。'''
from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditColumns, Base, JSONB


class OpsEventPlanDraft(Base, AuditColumns):
    '''status 取值：drafting / pending_review / effective / approved / rejected / archived。'''

    __tablename__ = 'ops_event_plan_draft'
    __table_args__ = (
        sa.CheckConstraint('length(instruction) <= 200', name='ck_ops_event_plan_draft_instruction_len'),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True), nullable=True, index=True)
    parent_draft_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True), nullable=True, index=True)
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False, index=True)
    title: Mapped[str] = mapped_column(sa.String(200), nullable=False, default='')
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # 用户提交的原文文本：拼接只替换目标章节的字节区间，绝不对整份稿重新序列化。
    content_text: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # 入库前已经 sanitize_instruction；DB 层再用 CHECK 兜底，201 字直接 IntegrityError。
    instruction: Mapped[str] = mapped_column(sa.String(200), nullable=False, default='')
    regenerated_sections: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    section_versions: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    review_queue_item_id: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
