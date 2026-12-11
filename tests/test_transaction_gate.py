# 状态门禁、配额与写入同事务：任一步失败整体回滚，不留下半个草稿。
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

from sqlalchemy import func, select

from app.clients.model_gateway import StubModelGateway
from app.core.config import get_settings
from app.core.db import build_engine, get_sessionmaker
from app.core.errors import ApiError
from app.models import Base, ModelCallQuota, OpsEventPlanDraft, OpsJob, ReviewOutbox
from app.ops import service
from app.ops.service import regenerate_section
from tests.conftest import draft_path, seed_draft


def test_status_gate_and_insert_share_transaction(client, draft, db, monkeypatch):
    def boom(**kwargs):
        raise ApiError(500, 'INJECTED', '写入阶段失败，用于验证整体回滚')

    monkeypatch.setattr(service, '_persist_new_draft', boom)
    before = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 500, resp.text
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == before
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0
    assert db.scalar(select(func.count()).select_from(ReviewOutbox)) == 0


def test_quota_not_consumed_on_409(client, draft_factory, db):
    effective = draft_factory(status='effective')
    resp = client.post(draft_path(effective.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 409, resp.text
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0


def test_concurrent_regenerate_same_draft_serialized_by_row_lock(tmp_path):
    # 同一源草稿的两次并发请求由行锁串行（不是靠「同章节唯一待复核版本」拒绝）：
    # 两次都成功各自落一条新草稿，配额各扣一次，outbox 各一条，不产生多余的 409。
    url = 'sqlite:///' + str(tmp_path / 'gate.db')
    engine = build_engine(url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(url)
    with factory() as session:
        draft = seed_draft(session)
        draft_id = draft.id
    settings = replace(get_settings(), daily_limit=20)
    barrier = Barrier(2)
    gateway = StubModelGateway()

    def attempt() -> int:
        session = factory()
        try:
            barrier.wait(timeout=10)
            regenerate_section(
                session=session, draft_id=draft_id, section='agenda',
                instruction='议程压缩到 2 小时', gateway=gateway, settings=settings,
            )
            return 202
        except ApiError as exc:
            return exc.status_code
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        results = sorted(future.result() for future in futures)
    assert results == [202, 202]
    with factory() as session:
        # 1 条源草稿 + 2 条子草稿：两版都留着，由复核人决定采用哪一版。
        assert session.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == 3
        assert session.scalar(select(func.count()).select_from(ReviewOutbox)) == 2
        assert session.scalar(select(func.coalesce(func.sum(ModelCallQuota.used), 0))) == 2
        children = session.execute(
            select(OpsEventPlanDraft).where(OpsEventPlanDraft.parent_draft_id == draft_id)
        ).scalars().all()
        assert len(children) == 2
        # 两版都指向源稿并入复核队列。
        assert {child.status for child in children} == {'pending_review'}
        assert {child.parent_job_id for child in children} != {None}


def test_quota_lost_between_precheck_and_consume_rolls_back(client, draft_factory, db, monkeypatch):
    # 预检说还有额度，但事务内扣减时额度已被并发请求抢走：
    # 必须整体回滚并返回同一个 429，不留下草稿 / outbox / 配额行。
    from app.ops import quota as quota_module

    monkeypatch.setattr(
        service, 'peek',
        lambda *args, **kwargs: quota_module.QuotaDecision(True, 0, 1, '2026-12-12T00:00:00+08:00', 0),
    )
    monkeypatch.setattr(
        service, 'consume',
        lambda *args, **kwargs: quota_module.QuotaDecision(False, 1, 1, '2026-12-12T00:00:00+08:00', 60),
    )
    draft = draft_factory(status='pending_review')
    before = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 429, resp.text
    body = resp.json()
    assert body['code'] == 'QUOTA_EXCEEDED'
    assert body['detail'] == {'used': 1, 'limit': 1, 'reset_at': '2026-12-12T00:00:00+08:00'}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == before
    assert db.scalar(select(func.count()).select_from(ReviewOutbox)) == 0
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0


def test_concurrent_regenerate_with_zero_quota_writes_nothing(tmp_path):
    # 配额 0 时的并发请求：每个都必须在预检阶段 429，且草稿/任务/outbox/配额行一个都不新增。
    url = 'sqlite:///' + str(tmp_path / 'quota-zero.db')
    engine = build_engine(url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(url)
    with factory() as session:
        draft_ids = [seed_draft(session, title='零配额源稿 ' + str(index)).id for index in range(4)]
        drafts_before = session.scalar(select(func.count()).select_from(OpsEventPlanDraft))
        jobs_before = session.scalar(select(func.count()).select_from(OpsJob))
    settings = replace(get_settings(), daily_limit=0)
    barrier = Barrier(4)
    gateway = StubModelGateway()

    def attempt(draft_id):
        session = factory()
        try:
            barrier.wait(timeout=10)
            regenerate_section(
                session=session, draft_id=draft_id, section='agenda',
                instruction='议程压缩到 2 小时', gateway=gateway, settings=settings,
            )
            return 202
        except ApiError as exc:
            return exc.status_code
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(attempt, draft_id) for draft_id in draft_ids]
        results = sorted(future.result() for future in futures)
    assert results == [429, 429, 429, 429]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == drafts_before
        assert session.scalar(select(func.count()).select_from(OpsJob)) == jobs_before
        assert session.scalar(select(func.count()).select_from(ReviewOutbox)) == 0
        assert session.scalar(select(func.count()).select_from(ModelCallQuota)) == 0


def test_concurrent_quota_limit_never_oversubscribed(tmp_path):
    # 6 个并发请求抢 3 个额度（各打各的源稿，行锁不互相排队）：
    # 恰好 3 个 202、3 个 429，配额只用 3，落库的草稿/outbox 也只有 3 条。
    url = 'sqlite:///' + str(tmp_path / 'quota-race.db')
    engine = build_engine(url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(url)
    with factory() as session:
        draft_ids = [seed_draft(session, title='并发配额源稿 ' + str(index)).id for index in range(6)]
    settings = replace(get_settings(), daily_limit=3)
    barrier = Barrier(6)
    gateway = StubModelGateway()

    def attempt(draft_id):
        session = factory()
        try:
            barrier.wait(timeout=10)
            regenerate_section(
                session=session, draft_id=draft_id, section='agenda',
                instruction='议程压缩到 2 小时', gateway=gateway, settings=settings,
            )
            return 202
        except ApiError as exc:
            return exc.status_code
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(attempt, draft_id) for draft_id in draft_ids]
        results = sorted(future.result() for future in futures)
    assert results == [202, 202, 202, 429, 429, 429]
    with factory() as session:
        assert session.scalar(select(func.coalesce(func.sum(ModelCallQuota.used), 0))) == 3
        assert session.scalar(select(func.count()).select_from(ReviewOutbox)) == 3
        # 6 条源稿 + 3 条成功写入的新草稿。
        assert session.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == 9


def test_repeated_rewrite_same_section_allowed(client, draft, db):
    # 同一源稿同一章节连续重写多版：每版都 202，不再有「同章节唯一待复核版本」的 409。
    first = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert first.status_code == 202, first.text
    second = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程改为 90 分钟'})
    assert second.status_code == 202, second.text
    third = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程增加签到环节'})
    assert third.status_code == 202, third.text
    ids = {first.json()['draft_id'], second.json()['draft_id'], third.json()['draft_id']}
    assert len(ids) == 3
    db.expire_all()
    children = db.execute(
        select(OpsEventPlanDraft).where(OpsEventPlanDraft.parent_draft_id == draft.id)
    ).scalars().all()
    assert len(children) == 3
    assert all(child.status == 'pending_review' for child in children)
