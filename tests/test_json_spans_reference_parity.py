'''标准库实现 vs 旧逐字符状态机的差分对照测试。

app/ops/json_spans.py 的 top_level_spans 现在是「标准库定位」：键用 json.decoder.scanstring，
值用 json.JSONDecoder().raw_decode，再用 json.loads 查重复键。旧的自研字符状态机原样保留在
tests/reference_json_spans.py（top_level_spans_reference），只作为对照参考，业务代码不得 import。

对同一份文本同时跑两份实现，断言：
1) 顶层键集合与每个值的 [start, end) 区间逐字符一致（紧凑 / indent=2 / indent=4 / tab / CRLF /
   \\uXXXX / 嵌套 / 字符串含括号与转义 / 未知顶层键 共 9 种排版）；
2) 用同一 formatter 按两份实现的区间拼接，输出逐字节一致；
3) 畸形输入两侧都拒绝，语义相同的错误给出同一个 code（粒度差异逐条钉在 KNOWN_DIVERGENCE）。
'''
from __future__ import annotations

import json

import pytest

from app.ops.json_spans import (
    JsonSpanError,
    apply_section,
    format_value_like_span,
    top_level_spans,
)
from tests.reference_json_spans import top_level_spans_reference

SECTIONS = ('agenda', 'roles', 'materials', 'promotion_plan', 'risks')

BASE = {
    'agenda': [
        {'time': '09:30', 'title': '签到', 'owner': '行政'},
        {'time': '10:00', 'title': '开场', 'note': '含括号 [a]{b} 与冒号: 的文案'},
    ],
    'roles': {'host': '主持人', 'assistants': ['A', 'B']},
    'materials': ['"引号"', '反斜杠 path', '方括号[0]'],
    'promotion_plan': [{'channel': '公众号', 'budget': 1200}],
    'risks': {'rain': '改期', 'venue': '备选场地'},
}

DEEP = {
    'agenda': {'a': {'b': {'c': [1, [2, [3, {'d': 'e'}]]]}}},
    'roles': [[], [{}], [{'x': [None, True, False]}]],
    'materials': '{}[]:,\\"',
    'promotion_plan': {'k': '含 ] } " 的字符串'},
    'risks': [],
}

STRINGS = {
    'agenda': '{"nested": "json-like"}',
    'roles': 'a"b\\c[d]{e}',
    'materials': 'tail}]"',
    'promotion_plan': [],
    'risks': {'quote': 'he said "ok"', 'brace': '{'},
}

UNKNOWN = dict(BASE)
UNKNOWN['notes'] = ['额外顶层键', {'a': 1}]
UNKNOWN['meta'] = {'generated_by': 'fixture', 'rev': 3}
UNKNOWN['bogus_top'] = []


def _layout_dumps(value: dict, **kwargs) -> str:
    return json.dumps(value, ensure_ascii=False, **kwargs)


LAYOUTS = {
    'compact': _layout_dumps(BASE, separators=(',', ':')),
    'indent2': _layout_dumps(BASE, indent=2),
    'indent4': _layout_dumps(BASE, indent=4),
    'tab': _layout_dumps(BASE, indent='\t'),
    'crlf': _layout_dumps(BASE, indent=2).replace('\n', '\r\n'),
    'unicode_escaped': json.dumps(BASE, ensure_ascii=True, indent=2),
    'nested': _layout_dumps(DEEP, indent=2),
    'strings_with_brackets': _layout_dumps(STRINGS, indent=2),
    'unknown_keys': _layout_dumps(UNKNOWN, indent=2),
}


@pytest.mark.parametrize('layout', sorted(LAYOUTS))
def test_spans_are_char_identical_to_reference(layout):
    text = LAYOUTS[layout]
    stdlib = top_level_spans(text)
    reference = top_level_spans_reference(text)
    # 区间是 (start, end) 元组，dict 相等即逐字符相等。
    assert stdlib == reference
    assert set(SECTIONS) <= set(stdlib)


@pytest.mark.parametrize('layout', sorted(LAYOUTS))
def test_slices_and_splice_are_byte_identical_to_reference(layout):
    '''同一 formatter + 两份实现的区间：切片解码相同、拼接结果逐字节相同。'''
    text = LAYOUTS[layout]
    decoded = json.loads(text)
    stdlib_spans = top_level_spans(text)
    reference_spans = top_level_spans_reference(text)
    for section in SECTIONS:
        start, end = stdlib_spans[section]
        ref_start, ref_end = reference_spans[section]
        assert (start, end) == (ref_start, ref_end)
        # 区间首尾都不含空白，切片本身就是该值的原始文本。
        assert text[start] not in ' \t\r\n'
        assert text[end - 1] not in ' \t\r\n'
        assert json.loads(text[start:end]) == decoded[section]
        value = {'replaced': True, 'section': section, 'n': [1, 2, 3]}
        from_stdlib = apply_section(text, section, value)
        formatted = format_value_like_span(text, ref_start, ref_end, value)
        from_reference = text[:ref_start] + formatted + text[ref_end:]
        assert from_reference == from_stdlib
        # 只替换目标区间：前缀逐字节不变，尾部原样保留在结尾。
        assert from_reference.startswith(text[:start])
        assert from_reference.endswith(text[end:])


ACCEPTED = [
    '{}',
    '{"agenda": []}',
    ' {\r\n  "agenda" : [1, 2] ,\r\n  "roles" : {}\r\n} ',
    '{"a": "\\u4e2d", "b": [true, false, null], "c": -1.5e3}',
]


def test_accepted_inputs_agree_on_spans():
    for text in ACCEPTED:
        assert top_level_spans(text) == top_level_spans_reference(text)


REJECTED = [
    '',
    '[]',
    '{"a": }',
    '{"a": 1,}',
    '{a: 1}',
    '{"a" 1}',
    '{"a": 1} x',
    '{"a": 1e}',
    '{"a": 01}',
    '{"a": 1.}',
    '{"a": 1, "a": 2}',
    '{"a": "\\q"}',
    '{"a": "abc}',
    '{"a": 1',
    '{"a": [1}',
    '{"a": truex}',
    '{"a": 1 2}',
    '{"a": "\x01"}',
    '{"a": "\\u12"}',
    '{"a": 1}\n{"b": 2}',
]


def _code(fn, text: str) -> str:
    try:
        fn(text)
    except JsonSpanError as exc:
        return exc.code
    return 'ACCEPTED'


@pytest.mark.parametrize('text', REJECTED)
def test_rejected_inputs_are_rejected_by_both(text):
    stdlib = _code(top_level_spans, text)
    reference = _code(top_level_spans_reference, text)
    assert stdlib != 'ACCEPTED'
    assert reference != 'ACCEPTED'
    if text in KNOWN_DIVERGENCE:
        assert (stdlib, reference) == KNOWN_DIVERGENCE[text]
    else:
        assert stdlib == reference


# 标准库与旧扫描器的判词粒度差异：两侧都拒绝，但对「根因」的归类不同。
# 逐条钉住当前取值，任何一侧改变分类都会被差分测试发现。
KNOWN_DIVERGENCE = {
    '{"a": -}': ('INVALID_VALUE', 'INVALID_NUMBER'),
    '{"a": [1,]}': ('INVALID_VALUE', 'TRAILING_COMMA'),
    '{"a": tru}': ('INVALID_VALUE', 'INVALID_LITERAL'),
    '{"a": NaN}': ('INVALID_LITERAL', 'INVALID_VALUE'),
    '{"a": Infinity}': ('INVALID_LITERAL', 'INVALID_VALUE'),
    '{"a": {"b": 1,}}': ('INVALID_OBJECT', 'TRAILING_COMMA'),
}