'''PostgreSQL 16 上的并发串行化：两条并发请求不产生死锁，也不丢写。

本机/CI 没有 PostgreSQL 时跳过并打印原因；有 PG（DATABASE_URL 指向 postgresql://）时实跑：
同一源草稿同一章节的两条请求由行锁串行（锁顺序固定为「草稿行 → outbox 行」），
结果只允许 {202} 或 {202, 503}，不存在 deadlock detected 或 half-write。
'''
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.clients.model_gateway import StubModelGateway
from app.core.config import get_settings
from app.core.db import build_engine
from app.core.errors import ApiError
from app.models import Base, OpsEventPlanDraft, ReviewOutbox
from app.ops.service import regenerate_section
from tests.conftest import seed_draft


def _pg_url() -> str | None:
    url = os.environ.get('DATABASE_URL', '')
    return url if url.startswith('postgresql') else None


def test_two_concurrent_requests_on_pg_serialize_without_deadlock():
    url = _pg_url()
    if not url:
        pytest.skip('no PostgreSQL DATABASE_URL: PG 并发用例跳过（离线跑法不覆盖此项）')
    engine = build_engine(url)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with factory() as session:
        draft_id = seed_draft(session).id
    settings = replace(get_settings(), daily_limit=20)
    gateway = StubModelGateway()
    barrier = threading.Barrier(2)

    def attempt() -> int:
        session = factory()
        try:
            barrier.wait(timeout=20)
            regenerate_section(
                session=session,
                draft_id=draft_id,
                section='agenda',
                instruction='议程压缩到 2 小时',
                gateway=gateway,
                settings=settings,
            )
            return 202
        except ApiError as exc:
            return exc.status_code
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        results = sorted(future.result(timeout=120) for future in futures)

    assert set(results) <= {202, 503}, results
    assert 202 in results, results
    with factory() as session:
        children = int(
            session.scalar(
                sa.select(sa.func.count())
                .select_from(OpsEventPlanDraft)
                .where(OpsEventPlanDraft.parent_draft_id == draft_id)
            )
            or 0
        )
        outbox = int(session.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox)) or 0)
    assert children == results.count(202), (results, children)
    assert outbox >= children, (results, outbox)
    print(f'PG_CONCURRENT results={results} children={children} outbox={outbox} deadlock=False')
