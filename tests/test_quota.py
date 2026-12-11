# 每日生成上限：落库计数（model_call_quota），多实例共享，不用 Redis。
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import Barrier

from sqlalchemy import func, select

from app.core.db import build_engine, get_sessionmaker
from app.models import Base, ModelCallQuota, OpsEventPlanDraft
from app.ops.quota import consume, daily_date, peek, reset_at
from tests.conftest import draft_path


def test_daily_date_uses_shanghai_date():
    moment = datetime(2026, 12, 9, 15, 59, tzinfo=timezone.utc)
    assert daily_date(moment).isoformat() == '2026-12-09'


def test_first_consume_is_one(db):
    decision = consume(db, 'quota-first', 5)
    db.commit()
    assert decision.allowed is True
    assert decision.used == 1
    row = db.get(ModelCallQuota, (daily_date(), 'quota-first'))
    assert row is not None and row.used == 1


def test_limit_exceeded_keeps_used_and_returns_reset_at(db):
    assert consume(db, 'quota-limit', 1).used == 1
    db.commit()
    blocked = consume(db, 'quota-limit', 1)
    db.commit()
    assert blocked.allowed is False
    assert blocked.used == 1
    assert blocked.limit == 1
    assert blocked.reset_at == reset_at()
    row = db.get(ModelCallQuota, (daily_date(), 'quota-limit'))
    assert row is not None and row.used == 1


def test_peek_is_read_only_and_agrees_with_consume(db):
    # 预检绝不建配额行：读一次之后表里仍是空的。
    first = peek(db, 'quota-peek', 2)
    assert (first.allowed, first.used, first.limit, first.retry_after) == (True, 0, 2, 0)
    db.commit()
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0
    for _ in range(2):
        assert consume(db, 'quota-peek', 2).allowed is True
        db.commit()
    blocked = peek(db, 'quota-peek', 2)
    assert blocked.allowed is False
    assert blocked.used == 2
    assert blocked.retry_after >= 1


def test_concurrent_two_connections_accumulate(tmp_path):
    url = 'sqlite:///' + str(tmp_path / 'quota.db')
    engine = build_engine(url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(url)
    barrier = Barrier(2)

    sessions = [factory(), factory()]

    def take_one(session) -> int:
        barrier.wait(timeout=10)
        decision = consume(session, 'quota-concurrent', 2)
        session.commit()
        session.close()
        return decision.used

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(take_one, session) for session in sessions]
        results = sorted(future.result() for future in futures)
    assert results == [1, 2]
    with factory() as session:
        row = session.get(ModelCallQuota, (daily_date(), 'quota-concurrent'))
        assert row is not None and row.used == 2


def test_quota_precheck_runs_before_draft_lookup(client, draft_factory, app_state, db):
    # 额度已满时，请求即使指向不存在的草稿也要先 429：预检在取锁/查草稿之前。
    app_state.settings = replace(app_state.settings, daily_limit=1)
    first = client.post(draft_path(draft_factory(status='pending_review').id, 'agenda'), json={'instruction': 'x'})
    assert first.status_code == 202, first.text
    ghost = uuid.uuid4()
    second = client.post(draft_path(ghost, 'agenda'), json={'instruction': 'x'})
    assert second.status_code == 429, second.text
    assert second.json()['code'] == 'QUOTA_EXCEEDED'
    db.expire_all()
    assert db.get(OpsEventPlanDraft, ghost) is None


def test_regenerate_consumes_one_unit_of_daily_quota(client, draft_factory, db):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body['daily_limit_used'] == 1
    assert body['daily_limit'] == 20
    db.expire_all()
    row = db.get(ModelCallQuota, (daily_date(), 'ops_demo'))
    assert row is not None and row.used == 1


def test_limit_reached_returns_429_and_used_unchanged(client, draft_factory, app_state, db):
    app_state.settings = replace(app_state.settings, daily_limit=1)
    first = client.post(draft_path(draft_factory(status='pending_review').id, 'agenda'), json={'instruction': 'x'})
    assert first.status_code == 202, first.text
    second = client.post(draft_path(draft_factory(status='pending_review').id, 'agenda'), json={'instruction': 'x'})
    assert second.status_code == 429, second.text
    body = second.json()
    assert body['code'] == 'QUOTA_EXCEEDED'
    assert body['detail']['used'] == 1
    assert body['detail']['limit'] == 1
    assert body['detail']['reset_at'].endswith('T00:00:00+08:00')
    db.expire_all()
    row = db.get(ModelCallQuota, (daily_date(), 'ops_demo'))
    assert row is not None and row.used == 1
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 1
