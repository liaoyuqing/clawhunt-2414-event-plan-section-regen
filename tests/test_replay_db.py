# 重放保护落库：两个独立 app 实例（各自独立内存 LRU）也不能重复使用同一签名。
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import draft_path, seed_draft
from tests.signing import signed_headers

JSON_HEADERS = {'Content-Type': 'application/json'}


def test_cross_instance_replay_is_rejected_by_database(db):
    draft = seed_draft(db)
    path = draft_path(draft.id, 'agenda')
    body = json.dumps({'instruction': '跨实例重放'}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    headers = {**JSON_HEADERS, **signed_headers(method='POST', path=path, body=body)}

    with TestClient(create_app()) as first:
        resp_first = first.post(path, content=body, headers=headers)
    assert resp_first.status_code == 202, resp_first.text

    # 第二个实例有自己的 ReplayGuard（进程内 LRU 为空），只能靠数据库唯一约束拦住。
    with TestClient(create_app()) as second:
        resp_second = second.post(path, content=body, headers=headers)
    assert resp_second.status_code == 401, resp_second.text
    payload = resp_second.json()
    assert payload['code'] == 'SIGNATURE_INVALID'
    assert payload['detail']['replay_scope'] == 'database'
