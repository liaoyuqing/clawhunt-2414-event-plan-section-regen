# 身份与入参校验：签名 401 / 403 / 422 全覆盖（对应 safety 指出的冒充、重放与注入风险）。
#
# 本文件刻意证明「没有任何未签名放行分支」：只带 X-Operator-Id 的请求一律 401，
# 签名错 / 时间戳超窗 / 重放同样 401；只有签名正确且入册的操作人才会进到业务逻辑。
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import OpsJob
from tests.conftest import draft_path, seed_draft
from tests.fixtures import OPERATOR_HEADER, OPERATOR_ID, SIGNATURE_HEADER, TIMESTAMP_HEADER
from tests.signing import signed_headers

BODY = json.dumps({'instruction': 'x'}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
JSON_HEADERS = {'Content-Type': 'application/json'}


def _bare_client(engine) -> TestClient:
    '''完全不带头部的客户端：用于 401 用例。'''
    return TestClient(create_app())


def _post(client, draft, section: str = 'agenda', headers: dict | None = None):
    return client.post(
        draft_path(draft.id, section),
        content=BODY,
        headers={**JSON_HEADERS, **(headers or {})},
    )


def test_missing_operator_header_returns_401(engine, db):
    draft = seed_draft(db)
    with _bare_client(engine) as client:
        resp = _post(client, draft)
    assert resp.status_code == 401, resp.text
    assert resp.json()['code'] == 'OPERATOR_NOT_AUTHENTICATED'


def test_operator_header_alone_is_never_enough(engine, db):
    '''只填 X-Operator-Id（预检指出的冒充路径）必须 401，不存在演示模式例外。'''
    draft = seed_draft(db)
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers={OPERATOR_HEADER: OPERATOR_ID})
    assert resp.status_code == 401, resp.text
    assert resp.json()['code'] == 'SIGNATURE_INVALID'


@pytest.mark.parametrize('bad', ['ab', 'Bad-Id', 'has space', 'x' * 33, 'dot.dot', 'semi;colon'])
def test_malformed_operator_header_returns_401(engine, db, bad):
    draft = seed_draft(db)
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers={OPERATOR_HEADER: bad})
    assert resp.status_code == 401, resp.text
    assert resp.json()['code'] == 'OPERATOR_NOT_AUTHENTICATED'


def test_wrong_signature_returns_401(engine, db):
    draft = seed_draft(db)
    headers = signed_headers(method='POST', path=draft_path(draft.id, 'agenda'), body=BODY)
    headers[SIGNATURE_HEADER] = 'f' * 64
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers=headers)
    assert resp.status_code == 401, resp.text
    assert resp.json()['code'] == 'SIGNATURE_INVALID'


@pytest.mark.parametrize('offset', [-121, 200])
def test_timestamp_outside_window_returns_401(engine, db, offset):
    draft = seed_draft(db)
    headers = signed_headers(
        method='POST', path=draft_path(draft.id, 'agenda'), body=BODY, timestamp=int(time.time()) + offset
    )
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers=headers)
    assert resp.status_code == 401, resp.text
    body = resp.json()
    assert body['code'] == 'OPERATOR_TIMESTAMP_OUT_OF_WINDOW'
    assert body['detail']['window_seconds'] == 120


def test_replayed_signature_returns_401(engine, db):
    '''同一签名（同一时间戳）第二次使用必须被重放保护拒绝。'''
    draft = seed_draft(db)
    headers = signed_headers(method='POST', path=draft_path(draft.id, 'agenda'), body=BODY)
    with _bare_client(engine) as client:
        first = _post(client, draft, headers=headers)
        second = _post(client, draft, headers=headers)
    assert first.status_code == 202, first.text
    assert second.status_code == 401, second.text
    assert second.json()['code'] == 'SIGNATURE_INVALID'


def test_unknown_operator_with_valid_signature_returns_403(engine, db):
    draft = seed_draft(db)
    before = {row.id for row in db.execute(select(OpsJob)).scalars().all()}
    headers = signed_headers(
        method='POST', path=draft_path(draft.id, 'agenda'), body=BODY, operator_id='ops_former'
    )
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers=headers)
    assert resp.status_code == 403, resp.text
    assert resp.json()['code'] == 'OPERATOR_FORBIDDEN'
    db.expire_all()
    after = {row.id for row in db.execute(select(OpsJob)).scalars().all()}
    assert after == before, '403 不应创建任何任务行'


def test_unknown_operator_id_without_secret_returns_401(engine, db):
    '''密钥映射里没有该 id 时签名无从校验，按签名无效 401，不泄露 id 是否存在。'''
    draft = seed_draft(db)
    headers = signed_headers(
        method='POST', path=draft_path(draft.id, 'agenda'), body=BODY, operator_id='nobody_here'
    )
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers=headers)
    assert resp.status_code == 401, resp.text
    assert resp.json()['code'] == 'SIGNATURE_INVALID'
    assert resp.json()['detail']['reason'] == 'unknown_operator'


def test_inactive_operator_with_valid_signature_returns_403(engine, db):
    draft = seed_draft(db)
    headers = signed_headers(
        method='POST', path=draft_path(draft.id, 'agenda'), body=BODY, operator_id='ops_retired'
    )
    with _bare_client(engine) as client:
        resp = _post(client, draft, headers=headers)
    assert resp.status_code == 403, resp.text
    assert resp.json()['code'] == 'OPERATOR_FORBIDDEN'


@pytest.mark.parametrize('bad_id', ['bad..id', 'x', 'a' * 65, 'not_a_uuid_value'])
def test_invalid_draft_id_returns_422(client, bad_id):
    resp = client.post(
        '/api/ops/event-plans/' + bad_id + '/sections/agenda/regenerate',
        json={'instruction': 'x'},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()['code'] == 'INVALID_DRAFT_ID'


def test_job_records_resolved_operator_id(client, db, draft_factory):
    draft = draft_factory(status='pending_review')
    before = {row.id for row in db.execute(select(OpsJob)).scalars().all()}
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩'})
    assert resp.status_code == 202, resp.text
    db.expire_all()
    jobs = [row for row in db.execute(select(OpsJob)).scalars().all() if row.id not in before]
    assert len(jobs) == 1
    assert jobs[0].staff_id == OPERATOR_ID
    assert jobs[0].created_by == OPERATOR_ID
    assert resp.json()['operator_id'] == OPERATOR_ID