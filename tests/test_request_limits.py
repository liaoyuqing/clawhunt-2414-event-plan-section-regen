# 请求体硬上限：超过 8KB 直接 413，不进入鉴权/模型调用。
from __future__ import annotations

import json

from tests.conftest import draft_path


def test_request_body_over_8kb_returns_413(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    body = json.dumps({'instruction': '议' * 3000}, ensure_ascii=False).encode('utf-8')
    assert len(body) > 8 * 1024
    resp = client.post(
        draft_path(draft.id, 'agenda'),
        content=body,
        headers={'content-type': 'application/json'},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()['code'] == 'REQUEST_TOO_LARGE'
    assert app_state.model_gateway.call_count == 0
