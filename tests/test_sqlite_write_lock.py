# SQLite 路径的并发串行化：写锁在状态检查之前真实拿到，写冲突 fail-closed。
#
# 判据来自实际行为而不是措辞：
# ① 进入状态检查时，另一条连接已拿不到排他写锁（RESERVED 锁已被本事务持有）；
# ② 两条并发请求在临界区的峰值并发是 1；
# ③ 拿不到写锁时显式 503 DB_WRITE_LOCK_UNAVAILABLE，且不留任何部分写入。
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.clients.model_gateway import StubModelGateway
from app.core.config import get_settings
from app.core.db import build_engine
from app.core.db_lock import WriteLockUnavailable
from app.core.errors import ApiError
from app.models import Base, ModelCallQuota, OpsEventPlanDraft, ReviewOutbox
from app.ops import service
from app.ops.outbox_worker import process_outbox
from app.ops.service import regenerate_section
from tests.conftest import seed_draft


def _file_engine(tmp_path: Path, *, timeout: float = 30.0):
    '''文件库 + 显式绑定的 sessionmaker：等锁上限由调用方指定，不吃进程级默认值。'''
    db_path = tmp_path / 'gate.db'
    engine = build_engine('sqlite:///' + str(db_path), sqlite_timeout=timeout)
    Base.metadata.create_all(engine)
    return db_path, sessionmaker(bind=engine, expire_on_commit=False, future=True)


def _counts(factory) -> tuple[int, int, int]:
    with factory() as session:
        return (
            int(session.scalar(select(func.count()).select_from(OpsEventPlanDraft)) or 0),
            int(session.scalar(select(func.coalesce(func.sum(ModelCallQuota.used), 0))) or 0),
            int(session.scalar(select(func.count()).select_from(ReviewOutbox)) or 0),
        )


def _settings():
    return replace(get_settings(), daily_limit=20)


def test_write_lock_is_held_when_status_is_checked(tmp_path, monkeypatch):
    '''状态检查那一刻，另一条连接已经抢不到写锁：证明锁在判定之前拿到。'''
    db_path, factory = _file_engine(tmp_path)
    with factory() as session:
        draft_id = seed_draft(session).id

    seen: dict[str, object] = {}
    original = service._require_pending_review

    def probe(draft):
        rival = sqlite3.connect(str(db_path), isolation_level=None, timeout=0.0)
        try:
            rival.execute('BEGIN EXCLUSIVE')
            seen['acquired_by_rival'] = True
        except sqlite3.OperationalError as exc:
            seen['acquired_by_rival'] = False
            seen['rival_error'] = str(exc)
        finally:
            rival.close()
        original(draft)

    monkeypatch.setattr(service, '_require_pending_review', probe)
    with factory() as session:
        result = regenerate_section(
            session=session, draft_id=draft_id, section='agenda',
            instruction='议程压缩到 2 小时', gateway=StubModelGateway(), settings=_settings(),
        )
    assert result.draft_id
    assert seen['acquired_by_rival'] is False, seen
    assert 'locked' in str(seen.get('rival_error', '')).lower(), seen
    print(
        f'LOCK_ORDER acquired_by_rival={seen["acquired_by_rival"]} '
        f'rival_error={seen.get("rival_error")}'
    )


def test_concurrent_requests_enter_gate_one_at_a_time(tmp_path, monkeypatch):
    '''两条并发请求不会同时进入「状态检查 → 扣配额 → 建草稿」临界区，峰值并发 = 1。'''
    _db_path, factory = _file_engine(tmp_path)
    with factory() as session:
        draft_id = seed_draft(session).id

    state = {'active': 0, 'peak': 0}
    guard = threading.Lock()
    original = service._require_pending_review

    def probe(draft):
        with guard:
            state['active'] += 1
            state['peak'] = max(state['peak'], state['active'])
        try:
            time.sleep(0.05)  # 放大窗口：没有写锁时两条请求会同时进来
            original(draft)
        finally:
            with guard:
                state['active'] -= 1

    monkeypatch.setattr(service, '_require_pending_review', probe)
    barrier = Barrier(2)
    gateway = StubModelGateway()

    def attempt() -> int:
        session = factory()
        try:
            barrier.wait(timeout=10)
            regenerate_section(
                session=session, draft_id=draft_id, section='agenda',
                instruction='议程压缩到 2 小时', gateway=gateway, settings=_settings(),
            )
            return 202
        except ApiError as exc:
            return exc.status_code
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        results = sorted(future.result() for future in futures)
    assert results == [202, 202], results
    assert state['peak'] == 1, state
    drafts, quota, outbox = _counts(factory)
    assert (drafts, quota, outbox) == (3, 2, 2)
    print(
        f'SERIALIZED results={results} peak_concurrent={state["peak"]} '
        f'drafts={drafts} quota_used={quota} outbox={outbox}'
    )


def test_write_conflict_fails_closed_without_partial_writes(tmp_path):
    '''外部连接占着写锁时：503 DB_WRITE_LOCK_UNAVAILABLE，不建草稿、不扣配额、不投队列。'''
    db_path, factory = _file_engine(tmp_path, timeout=0.2)
    with factory() as session:
        draft_id = seed_draft(session).id
    before = _counts(factory)

    holder = sqlite3.connect(str(db_path), isolation_level=None, timeout=0.2)
    try:
        holder.execute('BEGIN EXCLUSIVE')
        holder.execute('UPDATE ops_event_plan_draft SET status = status')
        with factory() as session, pytest.raises(ApiError) as excinfo:
            regenerate_section(
                session=session, draft_id=draft_id, section='agenda',
                instruction='议程压缩到 2 小时', gateway=StubModelGateway(), settings=_settings(),
            )
    finally:
        holder.rollback()
        holder.close()

    assert excinfo.value.status_code == 503
    assert excinfo.value.code == 'DB_WRITE_LOCK_UNAVAILABLE'
    after = _counts(factory)
    assert after == before
    print(
        f'WRITE_CONFLICT status={excinfo.value.status_code} code={excinfo.value.code} '
        f'dialect={excinfo.value.detail.get("dialect")} counts_before={before} counts_after={after}'
    )


def test_outbox_worker_fails_closed_on_write_conflict(tmp_path):
    '''worker 侧同一把锁：抢不到就抛 WriteLockUnavailable，不静默重试、不吞行。'''
    db_path, factory = _file_engine(tmp_path, timeout=0.2)
    with factory() as session:
        seed_draft(session)

    holder = sqlite3.connect(str(db_path), isolation_level=None, timeout=0.2)
    try:
        holder.execute('BEGIN EXCLUSIVE')
        with factory() as session, pytest.raises(WriteLockUnavailable):
            process_outbox(session, None)  # 抢锁阶段就失败，不会用到队列
    finally:
        holder.rollback()
        holder.close()
    print('OUTBOX_WRITE_CONFLICT raised=WriteLockUnavailable silent_retry=False')
