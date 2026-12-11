'''运营辅助任务表：整篇生成与分节重写共用一张表，parent_job_id 指向原任务。'''
from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditColumns, Base


class OpsJob(Base, AuditColumns):
    '''status 取值：queued / running / pending_review / completed / failed。'''

    __tablename__ = 'ops_job'

    staff_id: Mapped[str] = mapped_column(sa.String(64), nullable=False, index=True)
    feature_code: Mapped[str] = mapped_column(sa.String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(sa.String(32), nullable=False, index=True)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True), nullable=True, index=True)
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True), nullable=True, index=True)
    error_message: Mapped[str | None] = mapped_column(sa.String(512), nullable=True)
