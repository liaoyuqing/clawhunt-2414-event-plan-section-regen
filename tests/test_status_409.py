# AC2：源草稿已生效（effective）时调用返回 409（接口测试）。
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import ModelCallQuota
from tests.conftest import draft_path


@pytest.mark.parametrize('status', ['effective', 'approved', 'drafting', 'rejected', 'archived'])
def test_effective_draft_returns_409(client, draft_factory, status):
    draft = draft_factory(status=status)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body['code'] == 'DRAFT_NOT_PENDING_REVIEW'
    assert body['detail']['current_status'] == status
    assert body['detail']['required_status'] == 'pending_review'


def test_409_does_not_call_model_or_consume_quota(client, draft_factory, app_state, db):
    draft = draft_factory(status='effective')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 409
    assert app_state.model_gateway.call_count == 0
    assert app_state.review_queue.items == []
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0


def test_404_when_draft_missing(client):
    import uuid

    resp = client.post(draft_path(uuid.uuid4(), 'agenda'), json={'instruction': 'x'})
    assert resp.status_code == 404, resp.text
    assert resp.json()['code'] == 'DRAFT_NOT_FOUND'
