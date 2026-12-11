'''非规范排版源稿的拼接矩阵：14 类合法但非 canonical 的源稿都必须 202 且其余章节字节不动。

判据不是「看起来没变」，而是把源稿与子稿里同一章节的原始字节区间切出来逐字节比较：
源稿字节来自入库的 content_text，子稿字节来自落库的 content_text（也就是响应 content 的来源），
两侧都不重新序列化。任何一类出现 5xx、目标章节未变、或其余章节字节不等都算失败。
'''
from __future__ import annotations

import copy
import hashlib
import json

import pytest
import sqlalchemy as sa

from app.models import OpsEventPlanDraft
from app.ops.event_plan_schema import SECTIONS
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

TARGET = 'agenda'
OTHERS = [name for name in SECTIONS if name != TARGET]


def _base() -> dict:
    # 基准语义取自 tests.fixtures：满足 schemas/ops/event_plan.v1.json，
    # 因此模型桩对 agenda 的改写一定能通过子 Schema 校验；排版由下面各类构造器改写。
    return copy.deepcopy(SAMPLE_CONTENT)


def _reverse(value):
    if isinstance(value, dict):
        return {key: _reverse(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reverse(item) for item in value]
    return value


def _compact() -> str:
    return json.dumps(_base(), ensure_ascii=False, separators=(',', ':'))


def _indent_four() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent=4)


def _tab_indent() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent='\t')


def _unicode_escaped() -> str:
    return json.dumps(_base(), ensure_ascii=True, indent=2)


def _escaped_solidus() -> str:
    data = _base()
    data['promotion_plan'][0]['link'] = 'a/b'
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('/', '\\/')


def _reversed_keys() -> str:
    return json.dumps(_reverse(_base()), ensure_ascii=False, indent=2)


def _big_integers() -> str:
    data = _base()
    data['risks'][0]['budget'] = 9007199254740993
    return json.dumps(data, ensure_ascii=False, indent=2)


def _floats() -> str:
    data = _base()
    data['risks'][0]['temp'] = 1.0
    data['risks'][0]['ratio'] = 1000.0
    # 把 1000.0 写成指数形式 1e3：合法 JSON，但不是 json.dumps 的默认写法。
    return json.dumps(data, ensure_ascii=False, indent=2).replace('1000.0', '1e3')


def _literals() -> str:
    data = _base()
    data['risks'].append({'ok': True, 'draft': False, 'note': None})
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def _nested_arrays() -> str:
    data = _base()
    data['promotion_plan'] = [[], [[]], {'deep': [[1], []]}]
    return json.dumps(data, ensure_ascii=False, indent=2)


def _newline_strings() -> str:
    data = _base()
    data['risks'][0]['note'] = '第一行\n第二行\t制表'
    return json.dumps(data, ensure_ascii=False, indent=2)


def _emoji_surrogates() -> str:
    data = _base()
    data['risks'][0]['note'] = '\U0001F600\U0001F389'
    # ensure_ascii=True 把 emoji 写成 \\ud83d\\ude00 形式的代理对转义。
    return json.dumps(data, ensure_ascii=True, indent=2)


def _json_like_string() -> str:
    data = _base()
    data['risks'][0]['note'] = '{"a": [1, 2], "b": "}"}'
    return json.dumps(data, ensure_ascii=False, indent=2)


def _crlf() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent=2).replace('\n', '\r\n')


SOURCES = [
    ('compact', _compact),
    ('indent_four', _indent_four),
    ('tab_indent', _tab_indent),
    ('unicode_escaped', _unicode_escaped),
    ('escaped_solidus', _escaped_solidus),
    ('reversed_keys', _reversed_keys),
    ('big_integers', _big_integers),
    ('floats', _floats),
    ('literals', _literals),
    ('nested_arrays', _nested_arrays),
    ('newline_strings', _newline_strings),
    ('emoji_surrogates', _emoji_surrogates),
    ('json_like_string', _json_like_string),
    ('crlf', _crlf),
]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize('label,builder', SOURCES, ids=[name for name, _ in SOURCES])
def test_noncanonical_source_keeps_other_sections_byte_identical(
    client, db, draft_factory, label, builder
):
    source = builder()
    source_bytes = source.encode('utf-8')
    # 源稿的 JSON 语义与 content_text 保持一致，但文本排版完全保留原样。
    draft = draft_factory(content=json.loads(source), content_text=source)

    resp = client.post(draft_path(draft.id, TARGET), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, (label, resp.status_code, resp.text)
    body = resp.json()
    assert set(body['content']) == set(json.loads(source)), label

    db.expire_all()
    child = db.execute(
        sa.select(OpsEventPlanDraft).where(OpsEventPlanDraft.parent_draft_id == draft.id)
    ).scalars().one()
    child_bytes = child.content_text.encode('utf-8')

    assert raw_section_slice(source_bytes, TARGET) != raw_section_slice(child_bytes, TARGET), label
    for name in OTHERS:
        before = raw_section_slice(source_bytes, name)
        after = raw_section_slice(child_bytes, name)
        assert before == after, (label, name)
        assert body['section_byte_hashes'][name] == _sha(before), (label, name)

    assert json.loads(child.content_text) == body['content'], label
    db.refresh(draft)
    assert draft.content_text == source, label
    print(
        f'MATRIX class={label} status=202 other_sections_byte_identical={len(OTHERS)}/4 '
        f'target_changed=True other_sha256=' + ','.join(_sha(raw_section_slice(source_bytes, n))[:16] for n in OTHERS)
    )
    if label == SOURCES[-1][0]:
        print('RESULT: PASS cases=14 byte_identical=4/4')

