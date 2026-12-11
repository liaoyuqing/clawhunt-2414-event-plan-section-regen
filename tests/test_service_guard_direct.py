'''服务层第二道闸：绕过 HTTP 直接调 regenerate_section，非法 section 也在写库前被 422 拦下。

HTTP 路径先由路由参数的 SectionEnum 拦下（FastAPI 原生 422，app/main.py 只把默认错误体
映射成业务码 UNKNOWN_SECTION）；但那道闸只保护经过路由的请求。后台任务、补偿脚本这类
内部调用方直接调 service，必须由 service 自己再判一次，否则非法 section 会一路走到
切片与写库。本文件用直调 service 的方式证明这道守卫是活的：错误信封与 HTTP 路径一致
（422 / UNKNOWN_SECTION / allowed 五项），且不调模型、不扣配额、不写任何行。
'''
from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa

from app.clients.model_gateway import StubModelGateway
from app.core.errors import ApiError
from app.models import ModelCallQuota, OpsEventPlanDraft, ReviewOutbox
from app.ops.event_plan_schema import SECTIONS
from app.ops.service import regenerate_section
from tests.conftest import draft_path


def _table_counts(session) -> tuple[int, int, int]:
    '''(草稿数, outbox 数, 已用配额行数)：守卫必须在任何写入之前抛错，三者都不许变。'''
    drafts = int(session.scalar(sa.select(sa.func.count()).select_from(OpsEventPlanDraft)) or 0)
    outboxes = int(session.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox)) or 0)
    quotas = int(session.scalar(sa.select(sa.func.count()).select_from(ModelCallQuota)) or 0)
    return drafts, outboxes, quotas


def _direct_call(session, draft_id, section: str, *, instruction: str = '议程压缩到 2 小时'):
    '''不经路由，按内部调用方的方式直接调 service（网关用进程内桩）。'''
    gateway = StubModelGateway()
    with pytest.raises(ApiError) as excinfo:
        regenerate_section(
            session=session,
            draft_id=draft_id,
            section=section,
            instruction=instruction,
            gateway=gateway,
        )
    return excinfo.value, gateway


@pytest.mark.parametrize(
    'section', ['bogus', '', 'AGENDA', 'agenda_extra', 'budget', 'agenda%20']
)
def test_direct_service_call_rejects_unknown_section(db, draft_factory, section):
    draft = draft_factory(status='pending_review')
    before = _table_counts(db)
    before_text = draft.content_text

    error, gateway = _direct_call(db, draft.id, section)

    # 信封与 HTTP 路径同形：状态码、业务码、allowed 五项、detail 定位都一致。
    assert error.status_code == 422
    assert error.code == 'UNKNOWN_SECTION'
    body = error.to_body()
    assert body['allowed'] == list(SECTIONS)
    assert len(body['allowed']) == 5
    assert body['detail'][0]['loc'] == ['path', 'section']
    assert body['detail'][0]['input'] == section
    # 第二道闸在调模型、扣配额、写库之前：零副作用。
    assert gateway.call_count == 0
    db.expire_all()
    assert _table_counts(db) == before
    assert db.get(OpsEventPlanDraft, draft.id).content_text == before_text


def test_guard_runs_before_draft_lookup(db):
    '''守卫先于取草稿行：draft_id 根本不存在时也是 422 UNKNOWN_SECTION，不是 404。'''
    before = _table_counts(db)
    missing_id = uuid.uuid4()

    error, gateway = _direct_call(db, missing_id, 'bogus')

    assert error.status_code == 422
    assert error.code == 'UNKNOWN_SECTION'
    assert gateway.call_count == 0
    db.expire_all()
    assert _table_counts(db) == before


def test_guard_runs_before_instruction_validation(db, draft_factory):
    '''守卫先于 instruction 校验：非法 section + 超长 instruction 报 UNKNOWN_SECTION。

    顺序在服务层是固定的（section → instruction → 取锁），这里把顺序钉住，
    避免以后调换后同一请求换个错误码。
    '''
    draft = draft_factory(status='pending_review')
    before = _table_counts(db)

    error, gateway = _direct_call(db, draft.id, 'bogus', instruction='议' * 201)

    assert error.status_code == 422
    assert error.code == 'UNKNOWN_SECTION'
    assert gateway.call_count == 0
    db.expire_all()
    assert _table_counts(db) == before


def test_http_and_service_layers_report_the_same_envelope(client, db, draft_factory):
    '''两层闸给同一份错误信封：路由的 SectionEnum 与服务层守卫不互相矛盾。'''
    draft = draft_factory(status='pending_review')
    before = _table_counts(db)

    error, gateway = _direct_call(db, draft.id, 'bogus')
    resp = client.post(draft_path(draft.id, 'bogus'), json={'instruction': '议程压缩到 2 小时'})

    assert resp.status_code == error.status_code == 422
    assert resp.json()['code'] == error.code == 'UNKNOWN_SECTION'
    assert resp.json()['allowed'] == error.to_body()['allowed'] == list(SECTIONS)
    assert gateway.call_count == 0
    db.expire_all()
    assert _table_counts(db) == before
