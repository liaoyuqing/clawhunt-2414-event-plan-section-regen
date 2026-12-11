'''每日生成配额：按 (day, operator_id) 落库计数，跨进程/多实例共享。

只保留需求指定的三列；配额与业务草稿在同一个数据库事务边界内提交。
'''
from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ModelCallQuota(Base):
    __tablename__ = 'model_call_quota'

    day: Mapped[dt.date] = mapped_column(sa.Date, primary_key=True)
    operator_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    used: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
