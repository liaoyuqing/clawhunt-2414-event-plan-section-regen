'''复核队列 outbox：草稿与待投递消息同事务落库，worker 负责最终入队。'''
from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditColumns, Base, JSONB


class ReviewOutbox(Base, AuditColumns):
    '''一行对应一份新草稿的待投递消息；draft_id 唯一，重复投递不会产生第二个队列项。'''

    __tablename__ = 'review_outbox'
    __table_args__ = (sa.UniqueConstraint('draft_id', name='uq_review_outbox_draft_id'),)

    draft_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid(as_uuid=True), nullable=False, index=True)
    job_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True, index=True)
    last_error: Mapped[str | None] = mapped_column(sa.String(512), nullable=True)