# 入站既有草稿不是规范化字节（indent=4 / 键序打乱）时，分节重写照常拼接：
# 读路径不因排版差异返回 409，其余章节的原始字节逐字节不变，原稿一行不改。
from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from app.models import OpsEventPlanDraft
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import OTHER_SECTIONS, SAMPLE_CONTENT


def indent_four_text() -> str:
    '''合法 JSON，缩进 4、键序与原稿一致：与 canonical_text 的 indent=2 逐字节不同。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=False, indent=4)


def _reverse_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reverse_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reverse_keys(item) for item in value]
    return value


def unsorted_keys_text() -> str:
    '''合法 JSON，顶层与章节对象的键序倒序（indent=2）：不是 canonical 字节（键序未排序）。'''
    return json.dumps(_reverse_keys(SAMPLE_CONTENT), ensure_ascii=False, indent=2)


def _regenerate(client, draft: OpsEventPlanDraft) -> dict[str, Any]:
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    return resp.json()


def _child_text(db, body: dict[str, Any]) -> str:
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None and isinstance(child.content_text, str)
    return child.content_text


def test_regenerate_accepts_indent_four_source(client, draft_factory, db):
    source = indent_four_text()
    draft = draft_factory(status='pending_review', content_text=source)
    body = _regenerate(client, draft)
    child_text = _child_text(db, body)
    # 源稿缩进被原样保留：没有被重排成 canonical 的 indent=2。
    assert '\n    "title"' in child_text
    assert json.loads(child_text)['agenda'] == body['content']['agenda']
    # 原稿一行不改：仍是入站时的原始字节。
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source


def test_regenerate_accepts_unsorted_keys_source(client, draft_factory, db):
    source = unsorted_keys_text()
    draft = draft_factory(status='pending_review', content_text=source)
    body = _regenerate(client, draft)
    child_text = _child_text(db, body)
    # 顶层键序仍是源稿顺序（倒序），没有被 sort_keys 重排。
    assert list(json.loads(child_text)) == list(json.loads(source))
    assert list(json.loads(child_text)) != sorted(json.loads(source))
    assert json.loads(child_text)['risks'] == SAMPLE_CONTENT['risks']
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source


@pytest.mark.parametrize('source_factory', [indent_four_text, unsorted_keys_text], ids=['indent4', 'unsorted'])
def test_other_sections_raw_bytes_unchanged_for_noncanonical_source(client, draft_factory, db, source_factory):
    source = source_factory()
    draft = draft_factory(status='pending_review', content_text=source)
    body = _regenerate(client, draft)
    child_text = _child_text(db, body)
    before = source.encode('utf-8')
    after = child_text.encode('utf-8')
    for name in OTHER_SECTIONS:
        assert raw_section_slice(before, name) == raw_section_slice(after, name)
    # 目标区间之外逐字节相同：新稿 = 前缀 + 新值字节 + 尾段。
    # top_level_spans 返回的是字符下标，比较时换成源串的 UTF-8 字节。
    start, end = top_level_spans(source)['agenda']
    assert after.startswith(source[:start].encode('utf-8'))
    assert after.endswith(source[end:].encode('utf-8'))