# 写入口：本服务生成的新草稿必须是 canonical 文本、null 章节必须被拒绝，且不留半个草稿。
# 入站既有草稿不做规范化、也不因排版差异报错，见 tests/test_noncanonical_source.py。
from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from app.models import ModelCallQuota, OpsEventPlanDraft, ReviewOutbox
from app.ops.canonical import (
    CanonicalDrift,
    assert_canonical,
    canonical_text,
    persist_content,
)
from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import JsonSpanError
from app.ops.splice import splice_raw_text
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT


def _non_canonical() -> str:
    '''合法 JSON，但不是 canonical_text 的字节：无缩进、键序未排序。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=False, separators=(',', ':'))


def test_assert_canonical_accepts_canonical_text():
    text = canonical_text(SAMPLE_CONTENT)
    assert assert_canonical(text) == text


def test_assert_canonical_rejects_non_canonical_text():
    with pytest.raises(CanonicalDrift) as excinfo:
        assert_canonical(_non_canonical())
    assert excinfo.value.code == 'CANONICAL_DRIFT'


def test_persist_content_rejects_non_canonical_text(db, draft_factory):
    draft = draft_factory(status='pending_review')
    with pytest.raises(CanonicalDrift):
        persist_content(db, draft, _non_canonical())
    db.rollback()
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == canonical_text(SAMPLE_CONTENT)


def test_null_section_returns_422(client, draft_factory, app_state, db):
    app_state.model_gateway.forced_outputs['agenda'] = {'agenda': None}
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body['code'] == 'SECTION_NOT_NULLABLE'
    assert body['detail'] == {'section': 'agenda'}
    db.expire_all()
    children = db.scalar(
        sa.select(sa.func.count()).select_from(OpsEventPlanDraft).where(
            OpsEventPlanDraft.parent_draft_id == draft.id
        )
    )
    assert children == 0
    assert db.scalar(sa.select(sa.func.count()).select_from(ModelCallQuota)) == 0


def test_splice_rejects_missing_section():
    '''章节在原文里不存在时必须 SECTION_NOT_FOUND，不能静默写半份文档。'''
    partial = {name: SAMPLE_CONTENT[name] for name in SECTIONS if name != 'risks'}
    with pytest.raises(JsonSpanError) as excinfo:
        splice_raw_text(canonical_text(partial).encode('utf-8'), 'risks', [])
    assert excinfo.value.code == 'SECTION_NOT_FOUND'