# 14 类「合法但非 canonical」源稿矩阵：span 找齐、目标章节被替换、其余 4 章节
# 字节 sha256 全等、结果能 json.loads 回来。单元级与 HTTP 级各跑一遍，共 28 例。
from __future__ import annotations

import copy
import hashlib
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from app.models import OpsEventPlanDraft
from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice, splice_raw_text
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

TARGET = 'agenda'
OTHER = tuple(name for name in SECTIONS if name != TARGET)


def _content() -> dict[str, Any]:
    '''只保留五个章节键，且深拷贝：矩阵里会改嵌套值，不能污染共享样例。'''
    return copy.deepcopy({name: SAMPLE_CONTENT[name] for name in SECTIONS})


def _dumps(value: Any, **kwargs: Any) -> str:
    return json.dumps(value, ensure_ascii=False, **kwargs)


def _braces_content() -> dict[str, Any]:
    '''字符串值里塞逗号、花括号、方括号与引号：扫描器不能被字符串内部结构带偏。'''
    content = _content()
    content['roles'][0]['tasks'].append('按 {签到表} 分 [A/B] 组，备注 "内层逗号，括号"')
    content['materials'][0]['name'] = '物料包 {} [] , :'
    return content


def _numbers_content() -> dict[str, Any]:
    '''大整数、-0.0、超大指数：数字 token 不能被误当成结构字符。'''
    content = _content()
    content['materials'][0]['quantity'] = 123456789012345678901234567890
    content['materials'][0]['ratio'] = -0.0
    content['materials'][0]['score'] = 1e308
    return content


def _empty_content() -> dict[str, Any]:
    '''空数组与 null：值不是对象也不影响切片。'''
    content = _content()
    content['promotion_plan'] = []
    content['materials'] = []
    content['risks'] = None
    return content


def _escaped_ws_content() -> dict[str, Any]:
    '''字符串内含换行与制表符（写成 \n / \t 转义）。'''
    content = _content()
    content['roles'][0]['tasks'].append('第一行\n第二行\t制表符')
    return content


SOURCES: list[tuple[str, Callable[[], str]]] = [
    ('indent2', lambda: _dumps(_content(), indent=2)),
    ('indent4', lambda: _dumps(_content(), indent=4)),
    ('tab', lambda: _dumps(_content(), indent='\t')),
    ('compact', lambda: _dumps(_content(), separators=(',', ':'))),
    ('sort_keys', lambda: _dumps(_content(), indent=2, sort_keys=True)),
    ('ensure_ascii', lambda: json.dumps(_content(), ensure_ascii=True, indent=2)),
    ('trailing_newline', lambda: _dumps(_content(), separators=(',', ':')) + '\n'),
    ('trailing_space', lambda: _dumps(_content(), indent=2) + '   \n'),
    ('leading_space', lambda: '  \n\t' + _dumps(_content(), indent=2)),
    ('crlf', lambda: _dumps(_content(), indent=2).replace('\n', '\r\n')),
    ('braces_in_strings', lambda: _dumps(_braces_content(), indent=2)),
    ('big_numbers', lambda: _dumps(_numbers_content(), indent=2)),
    ('empty_and_null', lambda: _dumps(_empty_content(), indent=2)),
    ('escaped_ws_in_strings', lambda: _dumps(_escaped_ws_content(), indent=2)),
]
IDS = [name for name, _ in SOURCES]


def _rewritten_agenda(content: dict[str, Any]) -> list[dict[str, Any]]:
    agenda = [dict(item) for item in content['agenda']]
    agenda[0]['title'] = agenda[0]['title'] + '（重写）'
    return agenda


def _sha(raw: bytes, section: str) -> str:
    return hashlib.sha256(raw_section_slice(raw, section)).hexdigest()


def _assert_matrix(label: str, source: str, result: str, value: Any) -> None:
    '''矩阵的四条断言：5 个 span、目标被替换、其余 4 章节 sha256 全等、可回读。'''
    spans = top_level_spans(source)
    assert set(spans) == set(SECTIONS) and len(spans) == 5, label
    before = source.encode('utf-8')
    after = result.encode('utf-8')
    parsed = json.loads(result)
    assert isinstance(parsed, dict), label
    assert parsed[TARGET] == value, label
    assert raw_section_slice(before, TARGET) != raw_section_slice(after, TARGET), label
    kept = 0
    for name in OTHER:
        assert _sha(before, name) == _sha(after, name), (label, name)
        kept += 1
    if os.environ.get('MATRIX_VERBOSE') == '1':
        print('MATRIX ' + label + ' spans=5 kept_same=' + str(kept) + '/4 readback=True')


@pytest.mark.parametrize('label,source_factory', SOURCES, ids=IDS)
def test_splice_keeps_other_sections_for_noncanonical_source(label, source_factory):
    source = source_factory()
    value = _rewritten_agenda(json.loads(source))
    result = splice_raw_text(source.encode('utf-8'), TARGET, value)
    _assert_matrix(label, source, result, value)


@pytest.mark.parametrize('label,source_factory', SOURCES, ids=IDS)
def test_http_regenerate_accepts_noncanonical_source(client, draft_factory, db, label, source_factory):
    source = source_factory()
    draft = draft_factory(status='pending_review', content_text=source, content=json.loads(source))
    resp = client.post(draft_path(draft.id, TARGET), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, (label, resp.text)
    body = resp.json()
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None and isinstance(child.content_text, str), label
    _assert_matrix(label, source, child.content_text, body['content'][TARGET])
    before = source.encode('utf-8')
    for name in OTHER:
        assert body['section_byte_hashes'][name] == _sha(before, name), (label, name)
    # 原稿一行不改：仍是入站时的原始字节。
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source, label
