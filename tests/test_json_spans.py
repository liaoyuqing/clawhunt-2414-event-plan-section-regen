# 顶层 JSON 扫描器：紧凑/美化/空格/转义/嵌套/空对象/畸形输入。
from __future__ import annotations

import json

import pytest

from app.ops.json_spans import (
    JsonSpanError,
    _splice_text,
    apply_section,
    top_level_spans,
)
from app.ops.splice import raw_section_slice
from tests.fixtures import OTHER_SECTIONS, SAMPLE_CONTENT


def _pretty(value, **kwargs):
    return json.dumps(value, ensure_ascii=False, **kwargs)


def _changed_agenda():
    value = json.loads(json.dumps(SAMPLE_CONTENT['agenda']))
    value[0]['title'] = value[0]['title'] + '（重写）'
    return value


def _raw_variants():
    compact = _pretty(SAMPLE_CONTENT, separators=(',', ':'))
    indent = _pretty(SAMPLE_CONTENT, indent=2)
    spaced = _pretty(SAMPLE_CONTENT, separators=(', ', ': '))
    escaped = json.dumps(SAMPLE_CONTENT, ensure_ascii=True, indent=2)
    shuffled = {key: SAMPLE_CONTENT[key] for key in reversed(list(SAMPLE_CONTENT))}
    shuffled_raw = _pretty(shuffled, separators=(',', ':'))
    nested = {
        'agenda': {'blocks': [{'items': [1, 2, {'deep': ['x', 'y']}]}]},
        'roles': [{'name': '主持', 'tags': ['a', 'b']}],
        'materials': {'groups': [{'name': '物料', 'count': 2}]},
        'promotion_plan': [{'day': 1, 'channels': ['站内', '短信']}],
        'risks': {'levels': [{'name': '高', 'actions': ['预案']}]},
    }
    nested_raw = _pretty(nested, indent=4)
    unicode_raw = _pretty({'agenda': ['中文议程 😀'], 'roles': [{'name': '主持 🎤'}]}, indent=2)
    return [
        ('compact', compact),
        ('indent2', indent),
        ('spaced', spaced),
        ('unicode_escape', escaped),
        ('shuffled_keys', shuffled_raw),
        ('nested', nested_raw),
        ('chinese_emoji', unicode_raw),
    ]


@pytest.mark.parametrize('label,text', _raw_variants())
def test_spans_are_exact_and_reassembly_keeps_bytes(label, text):
    spans = top_level_spans(text)
    assert set(spans) == set(json.loads(text)), label
    for name, (start, end) in spans.items():
        assert text[start:end] == raw_section_slice(text.encode('utf-8'), name).decode('utf-8'), name
    # 用原文切片原位替换（不改值）必须逐字节还原整份 JSON。
    rebuilt = _splice_text(text, 'agenda', text[spans['agenda'][0]:spans['agenda'][1]])
    assert rebuilt.encode('utf-8') == text.encode('utf-8'), label


@pytest.mark.parametrize('label,text', _raw_variants())
def test_replacing_one_section_keeps_other_slices_byte_identical(label, text):
    spans = top_level_spans(text)
    changed = apply_section(text, 'agenda', _changed_agenda())
    for name in spans:
        if name == 'agenda':
            continue
        assert raw_section_slice(changed.encode('utf-8'), name) == raw_section_slice(text.encode('utf-8'), name), (label, name)
    assert raw_section_slice(changed.encode('utf-8'), 'agenda') != raw_section_slice(text.encode('utf-8'), 'agenda')
    assert list(json.loads(changed)) == list(json.loads(text))


def test_empty_object_has_no_spans_and_missing_key_is_typed():
    assert top_level_spans('{}') == {}
    with pytest.raises(JsonSpanError) as exc:
        raw_section_slice(b'{}', 'agenda')
    assert exc.value.code == 'SECTION_NOT_FOUND'
    assert not isinstance(exc.value, (IndexError, KeyError))


def test_escaped_key_is_decoded():
    text = '{"\\u0061genda": [1], "roles": []}'
    spans = top_level_spans(text)
    assert set(spans) == {'agenda', 'roles'}
    assert raw_section_slice(text.encode('utf-8'), 'agenda') == b'[1]'


@pytest.mark.parametrize(
    'bad',
    [
        '',
        'not json',
        '[1, 2]',
        '{"agenda": [1,}',
        '{"agenda": [1, 2],}',
        '{"agenda": "x" "y"}',
        '{"agenda": "\\q"}',
        '{"agenda": 1} trailing',
        '{"agenda": 01}',
        '{"agenda": [1, 2]',
        '{"agenda": tru}',
    ],
)
def test_malformed_json_raises_typed_error_not_index_or_key_error(bad):
    with pytest.raises(JsonSpanError) as exc:
        top_level_spans(bad)
    assert exc.value.code
    assert not isinstance(exc.value, (IndexError, KeyError))


def test_duplicate_top_level_key_is_rejected():
    with pytest.raises(JsonSpanError) as exc:
        top_level_spans('{"agenda": [], "agenda": []}')
    assert exc.value.code == 'DUPLICATE_KEY'


def test_invalid_utf8_bytes_is_typed_error():
    with pytest.raises(JsonSpanError) as exc:
        raw_section_slice(b'{"agenda": "\xff"}', 'agenda')
    assert exc.value.code == 'INVALID_UTF8'


def test_other_sections_constant_has_four_names():
    assert len(OTHER_SECTIONS) == 4

def test_u4e2d_escape_is_copied_verbatim():
    text = '{"agenda": ["\\u4e2d"], "roles": []}'
    raw = text.encode('utf-8')
    assert raw_section_slice(raw, 'agenda') == b'["\\u4e2d"]'
    assert _splice_text(text, 'roles', '[]') == text


@pytest.mark.parametrize(
    ('bad', 'offender'),
    [
        ('{"agenda": 1e}', 'e'),
        ('{"agenda": 1-2}', '-'),
        ('{"agenda": 01}', '1'),
        ('{"agenda": 1.}', '.'),
    ],
)
def test_strict_number_boundary_rejects_partial_tokens(bad, offender):
    # raw_decode 对数字宽松：这些前缀都会被标准库解出一个合法值（1 / 1 / 0 / 1），
    # 拦住它们的是 top_level_spans 的边界校验——值结束后的第一个字符必须 ∈ 空白 , } ] 或文本末尾。
    start = bad.index(':') + 1
    while bad[start] == ' ':
        start += 1
    _, end = json.JSONDecoder().raw_decode(bad, start)
    assert bad[end] == offender
    with pytest.raises(JsonSpanError) as exc:
        top_level_spans(bad)
    assert exc.value.code == 'INVALID_NUMBER'
    assert exc.value.pos == end


def test_invalid_result_is_rejected_before_returning():
    text = '{"agenda": 1, "roles": []}'
    with pytest.raises(JsonSpanError) as exc:
        _splice_text(text, 'agenda', '2', spans={'agenda': (1, 2)})
    assert exc.value.code == 'INVALID_RESULT'
