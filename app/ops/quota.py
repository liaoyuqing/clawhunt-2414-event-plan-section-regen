'''每日生成上限：整篇生成与章节重写**共用同一个计数器**，计数落在业务库。

表：model_call_quota(day DATE, operator_id TEXT, used INT, PRIMARY KEY(day, operator_id))。
日期按 Asia/Shanghai 的自然日计算；取用与草稿写入在同一个数据库事务里提交，
因此不需要 Redis，多实例部署下也不会各算各的。
'''
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.model_call_quota import ModelCallQuota

CST = timezone(timedelta(hours=8))


def daily_date(moment: datetime | None = None) -> date:
    now = moment or datetime.now(CST)
    return now.astimezone(CST).date()


def reset_at(moment: datetime | None = None) -> str:
    now = (moment or datetime.now(CST)).astimezone(CST)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tomorrow.isoformat()


def seconds_to_reset(moment: datetime | None = None) -> int:
    now = (moment or datetime.now(CST)).astimezone(CST)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


@dataclass
class QuotaDecision:
    allowed: bool
    used: int
    limit: int
    reset_at: str
    retry_after: int


def _insert_for(session: Session):
    dialect = session.get_bind().dialect.name
    if dialect == 'postgresql':
        return pg_insert
    if dialect == 'sqlite':
        return sqlite_insert
    raise RuntimeError('unsupported quota database dialect: ' + dialect)


def peek(
    session: Session,
    operator_id: str,
    limit: int,
    moment: datetime | None = None,
) -> QuotaDecision:
    '''只读预检：不写配额行、不加锁，只回答「此刻还有没有额度」。

    调用方把它放在取写锁/调模型之前，额度见底时连行锁都不等就 429。
    预检不是权威判定：预检与扣减之间额度可能被并发请求抢走，真正扣减仍由
    consume 在业务事务里完成，届时 allowed=False 会让整个业务事务回滚。
    '''
    day = daily_date(moment)
    used = session.execute(
        select(ModelCallQuota.used).where(
            ModelCallQuota.day == day,
            ModelCallQuota.operator_id == operator_id,
        )
    ).scalar_one_or_none()
    used_now = int(used or 0)
    allowed = used_now < limit
    return QuotaDecision(
        allowed=allowed,
        used=used_now,
        limit=limit,
        reset_at=reset_at(moment),
        retry_after=0 if allowed else seconds_to_reset(moment),
    )


def consume(
    session: Session,
    operator_id: str,
    limit: int,
    moment: datetime | None = None,
) -> QuotaDecision:
    '''原子取用 1 次额度；返回 allowed=False 时数据库里的 used 保持不变。

    INSERT ... ON CONFLICT DO UPDATE ... WHERE used < limit RETURNING used
    是单条语句，两个实例同时到达时由数据库行锁串行化，不会超发。
    '''
    day = daily_date(moment)
    insert = _insert_for(session)(ModelCallQuota).values(day=day, operator_id=operator_id, used=1)
    stmt = insert.on_conflict_do_update(
        index_elements=[ModelCallQuota.day, ModelCallQuota.operator_id],
        set_={'used': ModelCallQuota.used + 1},
        where=ModelCallQuota.used < limit,
    ).returning(ModelCallQuota.used)
    used = session.execute(stmt).scalar_one_or_none()
    if used is None:
        # WHERE 不成立时 UPSERT 不更新任何行，也就没有 RETURNING 行。
        return QuotaDecision(
            allowed=False,
            used=limit,
            limit=limit,
            reset_at=reset_at(moment),
            retry_after=seconds_to_reset(moment),
        )
    return QuotaDecision(
        allowed=True,
        used=int(used),
        limit=limit,
        reset_at=reset_at(moment),
        retry_after=seconds_to_reset(moment),
    )
