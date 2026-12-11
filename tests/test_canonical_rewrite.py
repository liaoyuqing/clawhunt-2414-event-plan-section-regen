# 字节拼接：新稿 = 原文字节前缀 + 新值 + 原文字节尾段；canonical 文本上两者逐字节相等。
from __future__ import annotations

import json

import sqlalchemy as sa

from app.models import OpsEventPlanDraft
from app.ops.canonical import canonical_section_bytes, canonical_text
from app.ops.splice import splice_raw_text
from tests.conftest import draft_path
from tests.fixtures import OTHER_SECTIONS, SAMPLE_CONTENT


def _changed_agenda() -> list[dict]:
    return [
        {
            'start': '09:30',
            'end': '10:30',
            'title': '开场与会员日介绍（重写）',
            'format': '开场',
            'owner_role': '主持人',
        }
    ]


def test_other_sections_canonical_bytes_identical(client, draft_factory, db):
    draft = draft_factory(status='pending_review')
    source_text = draft.content_text
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    child = resp.json()['content']
    db.expire_all()
    child_row = db.scalar(
        sa.select(OpsEventPlanDraft).where(OpsEventPlanDraft.parent_draft_id == draft.id)
    )
    assert child_row is not None
    expected = json.loads(source_text)
    expected['agenda'] = child['agenda']
    assert child_row.content_text == canonical_text(expected)
    for name in OTHER_SECTIONS:
        assert canonical_section_bytes(child, name) == canonical_section_bytes(json.loads(source_text), name), name
    assert canonical_section_bytes(child, 'agenda') != canonical_section_bytes(json.loads(source_text), 'agenda')


def test_recompose_equals_canonical_dump():
    source_text = canonical_text(SAMPLE_CONTENT)
    value = _changed_agenda()
    expected = json.loads(source_text)
    expected['agenda'] = value
    out = splice_raw_text(source_text.encode('utf-8'), 'agenda', value)
    assert out == canonical_text(expected)
    assert out == canonical_text(json.loads(out))


def test_source_text_unchanged(client, draft_factory, db):
    draft = draft_factory(status='pending_review')
    before_text = draft.content_text
    before_content = json.loads(before_text)
    resp = client.post(draft_path(draft.id, 'roles'), json={'instruction': '分工再精简'})
    assert resp.status_code == 202, resp.text
    db.expire_all()
    again = db.get(OpsEventPlanDraft, draft.id)
    assert again is not None
    assert again.content_text == before_text
    assert again.content == before_content


def test_idempotent_regenerate():
    value = _changed_agenda()
    source_text = canonical_text(SAMPLE_CONTENT)
    once = splice_raw_text(source_text.encode('utf-8'), 'agenda', value)
    twice = splice_raw_text(once.encode('utf-8'), 'agenda', value)
    assert once == twice
    assert json.loads(once)['agenda'] == value


def test_canonical_text_is_sorted_and_readable():
    text = canonical_text(SAMPLE_CONTENT)
    assert text == json.dumps(SAMPLE_CONTENT, sort_keys=True, indent=2, ensure_ascii=False)
    assert '\n  "agenda"' in text
    assert r'\u4e2d' not in text
