# 已用签名表：跨实例的重放保护（进程内 LRU 只是一级缓存）。
# signature 为主键：同一签名第二次 INSERT 必然撞唯一约束，即判定为重放。
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class OpsSignatureNonce(Base):
    '''签名的一次性记录：seen_at 早于窗口的记录可被惰性清理。'''

    __tablename__ = 'ops_signature_nonce'

    signature: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    operator_id: Mapped[str] = mapped_column(sa.String(32), nullable=False, index=True)
    seen_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
