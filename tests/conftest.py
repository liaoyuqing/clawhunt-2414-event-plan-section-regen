# pytest 夹具：内存 SQLite + 接口桩，离线可跑，不需要网络与中间件。
from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
import sqlalchemy as sa
from sqlalchemy.orm import Session

from tests.fixtures import OPERATOR_ID, OPERATOR_SECRETS, ORG_ID, SAMPLE_CONTENT, SITE_ID, STAFF_ID

# 必须在导入 app.* 之前设置环境变量（配置只从环境变量读取）。
# 默认走内存 SQLite（无环境的离线跑法）；显式传入 DATABASE_URL 时原样尊重，
# 用于在同一套用例上跑 PostgreSQL 16 生产栈（见 evidence/pg16-pytest.log）。
os.environ.setdefault('DATABASE_URL', 'sqlite://')
os.environ.setdefault('OPS_DAILY_LIMIT', '20')
os.environ['MODEL_GATEWAY_MODE'] = 'stub'
os.environ['REVIEW_QUEUE_MODE'] = 'stub'
os.environ['DEFAULT_ORG_ID'] = 'org-demo'
os.environ['DEFAULT_SITE_ID'] = 'site-demo'
os.environ['DEFAULT_STAFF_ID'] = 'staff-demo'
os.environ['APP_OPERATOR_HEADER'] = 'X-Operator-Id'
os.environ['APP_SIGNATURE_WINDOW_SECONDS'] = '120'
os.environ['APP_OPERATOR_SECRETS'] = json.dumps(OPERATOR_SECRETS)

from app.core import config as config_module  # noqa: E402
from app.core.db import get_engine, get_sessionmaker  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import (  # noqa: E402
    Base,
    ModelCallQuota,
    Operator,
    OpsEventPlanDraft,
    OpsJob,
    OpsSignatureNonce,
    ReviewOutbox,
)
from app.ops.canonical import canonical_text  # noqa: E402
from app.seed import DEMO_OPERATORS, seed_operators  # noqa: E402
from tests.signing import AuthedClient, signed_headers  # noqa: E402

config_module._settings = None


@pytest.fixture(scope='session')
def engine():
    eng = get_engine()
    Base.metadata.create_all(eng)
    session = get_sessionmaker()()
    try:
        seed_operators(session)
    finally:
        session.close()
    return eng


@pytest.fixture()
def db(engine) -> Iterator[Session]:
    factory = get_sessionmaker()
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def clean_quota(engine) -> None:
    '''每个用例从空的配额表开始，避免不同用例共用同一个操作人/日期时互相累加。'''
    with engine.begin() as conn:
        conn.execute(sa.delete(ModelCallQuota))


@pytest.fixture(autouse=True)
def reset_draft_tables(engine) -> None:
    '''每个用例从空的 outbox / 草稿 / 任务表开始：用例之间不共享任何库内行。

    顺序无关（pytest -p randomly 打乱顺序）靠这条兜底：没有任何用例能看见另一条用例
    留下的草稿，所谓「共用同一个默认草稿」「上一条用例的待投递行被 worker 一并处理」
    在物理上不可能发生。删除方向按外键倒着来：outbox → 草稿 → 任务。

    登录操作人与签名 nonce 不在清理范围内（见 clean_quota / clean_signature_nonce）：
    前者是会话级种子数据，后者有独立的隔离夹具。
    '''
    with engine.begin() as conn:
        conn.execute(sa.delete(ReviewOutbox))
        conn.execute(sa.delete(OpsEventPlanDraft))
        conn.execute(sa.delete(OpsJob))


@pytest.fixture(autouse=True)
def clean_signature_nonce(engine) -> None:
    '''每个用例从空的已用签名表开始。

    内存 SQLite 每次运行都是新库，落库的重放保护天然不会串味；换成 PostgreSQL 这类
    持久库后，上一次运行写入的 nonce 仍在表里，固定时间戳的签名会被判成重放而全线 401。
    这里清的是**测试隔离**用的 nonce 表，产品侧的跨实例重放保护（主键唯一）不受影响，
    tests/test_replay_db.py 与 tests/test_replay_concurrent.py 仍单独验证它。
    '''
    with engine.begin() as conn:
        conn.execute(sa.delete(OpsSignatureNonce))


@pytest.fixture()
def client(engine) -> Iterator[TestClient]:
    app = create_app()
    # 每个请求现签：签名覆盖 method/path/body，不能预先固定。
    with AuthedClient(app, operator_id=OPERATOR_ID) as test_client:
        yield test_client


@pytest.fixture()
def app_state(client) -> Any:
    return client.app.state


def seed_draft(
    session: Session,
    *,
    status: str = 'pending_review',
    content: dict[str, Any] | None = None,
    content_text: str | None = None,
    title: str = '秋季会员日活动方案',
) -> OpsEventPlanDraft:
    job = OpsJob(
        org_id=ORG_ID,
        site_id=SITE_ID,
        created_by=STAFF_ID,
        staff_id=STAFF_ID,
        feature_code='ops.event_plan',
        status='pending_review',
    )
    session.add(job)
    session.flush()
    draft = OpsEventPlanDraft(
        org_id=ORG_ID,
        site_id=SITE_ID,
        created_by=STAFF_ID,
        job_id=job.id,
        parent_job_id=None,
        status=status,
        title=title,
        content=content if content is not None else SAMPLE_CONTENT,
        regenerated_sections=[],
        section_versions={},
    )
    if content_text is None:
        content_text = canonical_text(content if content is not None else SAMPLE_CONTENT)
    draft.content_text = content_text
    session.add(draft)
    session.commit()
    session.refresh(draft)
    return draft


@pytest.fixture()
def draft(db) -> OpsEventPlanDraft:
    '''单条用例自己的源草稿：每次请求夹具都现 INSERT 一行，不是模块级共享对象。'''
    return seed_draft(db)


@pytest.fixture()
def draft_factory(db):
    '''现建草稿的工厂：用例按需造自己的源稿，不依赖模块级默认草稿。

    每次调用都 INSERT 一条新的 pending_review 草稿（默认内容相同、id 不同），
    AC2/AC3 这类「同一路由不同状态/不同 section」的用例各自现建源稿，
    断言顺序无关；配合 reset_draft_tables，前一条用例的行也不会残留到这里。
    '''

    def _make(**kwargs) -> OpsEventPlanDraft:
        return seed_draft(db, **kwargs)

    return _make


def draft_path(draft_id: uuid.UUID, section: str) -> str:
    return '/api/ops/event-plans/' + str(draft_id) + '/sections/' + section + '/regenerate'
