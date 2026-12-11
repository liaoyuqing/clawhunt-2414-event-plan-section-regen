'''复核队列 outbox worker：轮询未投递行，幂等入队，失败指数退避。'''
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.clients.review_queue import ReviewQueue, ReviewQueueItem
from app.core.db_lock import WriteLockUnavailable, is_busy_error
from app.models.ops_event_plan_draft import OpsEventPlanDraft
from app.models.review_outbox import ReviewOutbox

MAX_BACKOFF_SECONDS = 300


def _lock_rows(session: Session, limit: int, now: datetime) -> list[ReviewOutbox]:
    dialect = session.get_bind().dialect.name
    if dialect == 'sqlite':
        # SQLite 没有 FOR UPDATE SKIP LOCKED：先用一条真实写入语句取 RESERVED 锁
        # （no-op UPDATE），再读待投递行；冲突时抛 WriteLockUnavailable，绝不静默重试。
        try:
            session.execute(
                sa.update(ReviewOutbox)
                .where(ReviewOutbox.dispatched_at.is_(None))
                .values(attempts=ReviewOutbox.attempts)
                .execution_options(synchronize_session=False)
            )
        except OperationalError as exc:
            if not is_busy_error(exc):
                raise
            session.rollback()
            raise WriteLockUnavailable('SQLite 写锁被占用，本轮 outbox 未投递') from exc
    stmt = (
        sa.select(ReviewOutbox)
        .where(ReviewOutbox.dispatched_at.is_(None))
        .where(
            sa.or_(
                ReviewOutbox.next_attempt_at.is_(None),
                ReviewOutbox.next_attempt_at <= now,
            )
        )
        .order_by(ReviewOutbox.created_at.asc())
        .limit(limit)
    )
    if dialect == 'postgresql':
        # 统一锁顺序：先锁源草稿行，再锁 outbox 行（与请求路径「草稿 → outbox」一致），
        # 两条路径不会交叉加锁，因此不存在死锁；skip_locked 让多 worker 互不阻塞。
        draft_ids = list(session.scalars(
            sa.select(ReviewOutbox.draft_id)
            .where(ReviewOutbox.dispatched_at.is_(None))
            .where(
                sa.or_(
                    ReviewOutbox.next_attempt_at.is_(None),
                    ReviewOutbox.next_attempt_at <= now,
                )
            )
            .order_by(ReviewOutbox.created_at.asc())
            .limit(limit)
        ).all())
        if draft_ids:
            session.execute(
                sa.select(OpsEventPlanDraft.id)
                .where(OpsEventPlanDraft.id.in_(sorted(set(draft_ids), key=str)))
                .order_by(OpsEventPlanDraft.id)
                .with_for_update()
            )
        stmt = stmt.with_for_update(skip_locked=True)
    return list(session.scalars(stmt).all())


def _payload_to_item(payload: dict[str, Any]) -> ReviewQueueItem:
    return ReviewQueueItem(
        draft_id=payload['draft_id'],
        job_id=payload['job_id'],
        parent_job_id=payload.get('parent_job_id'),
        parent_draft_id=payload['parent_draft_id'],
        section=payload['section'],
        content=payload['content'],
        review_level=payload.get('review_level', 'L1'),
    )


def process_outbox(
    session: Session,
    review_queue: ReviewQueue,
    *,
    limit: int = 10,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    '''投递最多 limit 条；成功置 dispatched_at，失败 attempts+1 并指数退避。'''
    moment = now or datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []
    for row in _lock_rows(session, limit, moment):
        try:
            queue_item_id = review_queue.add_draft(_payload_to_item(row.job_payload))
        except Exception as exc:  # 队列不可用时保留行，交给下一轮
            row.attempts = int(row.attempts or 0) + 1
            row.last_error = str(exc)[:512]
            row.next_attempt_at = moment + timedelta(
                seconds=min(MAX_BACKOFF_SECONDS, 2 ** row.attempts)
            )
            attempts = row.attempts
            outbox_id = str(row.id)
            session.commit()
            results.append({
                'outbox_id': outbox_id,
                'status': 'failed',
                'attempts': attempts,
                'error': str(exc)[:512],
            })
            continue
        row.dispatched_at = moment
        row.last_error = None
        row.next_attempt_at = None
        draft = session.get(OpsEventPlanDraft, row.draft_id)
        if draft is not None:
            draft.review_queue_item_id = queue_item_id
        outbox_id = str(row.id)
        session.commit()
        results.append({
            'outbox_id': outbox_id,
            'status': 'dispatched',
            'review_queue_item_id': queue_item_id,
        })
    return results


def main() -> int:
    '''python -m app.ops.outbox_worker：单轮投递，供 cron/常驻进程调用。'''
    from app.core.config import get_settings
    from app.core.db import get_sessionmaker
    from app.main import build_review_queue

    settings = get_settings()
    factory = get_sessionmaker()
    queue = build_review_queue(settings)
    with factory() as session:
        try:
            results = process_outbox(session, queue)
        except WriteLockUnavailable as exc:
            # 写冲突显式失败：不重试、不吞掉，交给调度方下一轮再投。
            print(json.dumps({'dispatched': [], 'status': 'write_lock_unavailable', 'error': str(exc)}, ensure_ascii=False))
            return 3
    print(json.dumps({'dispatched': results}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())