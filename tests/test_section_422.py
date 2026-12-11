# AC3：section 不在 5 种取值内返回 422（接口测试）。
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import ModelCallQuota
from app.ops.event_plan_schema import SECTIONS
from tests.conftest import draft_path


@pytest.mark.parametrize('section', ['budget', 'summary', 'AGENDA', 'agenda_extra', 'agenda%20'])
def test_unknown_section_returns_422(client, draft_factory, section):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, section), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body['code'] == 'UNKNOWN_SECTION'
    assert body['allowed'] == list(SECTIONS)


def test_framework_returns_422_for_bogus_section_with_mapped_body(client, draft_factory):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'bogus'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body['code'] == 'UNKNOWN_SECTION'
    assert body['allowed'] == list(SECTIONS)
    assert body['detail'][0]['loc'] == ['path', 'section']


def test_all_five_declared_sections_are_accepted(client, draft_factory):
    draft = draft_factory(status='pending_review')
    for section in SECTIONS:
        resp = client.post(draft_path(draft.id, section), json={'instruction': '保持当前结构'})
        assert resp.status_code == 202, (section, resp.text)


def test_422_for_unknown_section_does_not_call_model(client, draft_factory, app_state, db):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'budget'), json={'instruction': 'x'})
    assert resp.status_code == 422
    assert app_state.model_gateway.call_count == 0
    assert db.scalar(select(func.count()).select_from(ModelCallQuota)) == 0


def test_instruction_longer_than_200_chars_returns_422(client, draft_factory):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议' * 201})
    assert resp.status_code == 422, resp.text
    assert resp.json()['code'] == 'INSTRUCTION_TOO_LONG'


def test_instruction_of_exactly_200_chars_is_accepted(client, draft_factory):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议' * 200})
    assert resp.status_code == 202, resp.text
