# 操作人白名单表：身份必须真实校验，不能靠请求头自由冒充。
# operator_id 为主键（lead 指定）；同时保留统一审计字段。
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class Operator(Base):
    '''运营平台操作人。active=false 表示已停用，不得执行写操作。'''

    __tablename__ = 'operators'

    operator_id: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    display_name: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    role: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)
    org_id: Mapped[str] = mapped_column(sa.String(64), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(sa.String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=utcnow)
    created_by: Mapped[str] = mapped_column(sa.String(64), nullable=False, default='system')
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True, default=None)
