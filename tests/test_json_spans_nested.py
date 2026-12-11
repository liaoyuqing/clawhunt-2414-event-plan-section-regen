# AC1 反例：嵌套同名键、乱序、特殊字符、非标准空白都只能命中顶层 span。
from __future__ import annotations

import json

from app.ops.json_spans import _splice_text, top_level_spans
from app.ops.splice import raw_section_slice

OTHER = ('roles', 'materials', 'promotion_plan', 'risks')


def _other_slices_equal(before: str, after: str) -> None:
    for name in OTHER:
        assert raw_section_slice(after.encode('utf-8'), name) == raw_section_slice(before.encode('utf-8'), name), name


def test_nested_same_name_key_never_becomes_top_level_span():
    text = '{"agenda":{"blocks":[{"agenda":"nested"}]},"materials":{"agenda":"嵌套同名键"}}'
    spans = top_level_spans(text)
    assert set(spans) == {'agenda', 'materials'}
    assert text[spans['agenda'][0]:spans['agenda'][1]] == '{"blocks":[{"agenda":"nested"}]}'
    changed = _splice_text(text, 'agenda', '{"blocks":[]}')
    assert raw_section_slice(changed.encode('utf-8'), 'materials') == raw_section_slice(text.encode('utf-8'), 'materials')


def test_shuffled_key_order_keeps_materials_before_agenda():
    text = '{"materials":{"agenda":"x"},"roles":[],"agenda":[1],"promotion_plan":[],"risks":[]}'
    spans = top_level_spans(text)
    assert list(spans) == ['materials', 'roles', 'agenda', 'promotion_plan', 'risks']
    changed = _splice_text(text, 'agenda', '[2]')
    _other_slices_equal(text, changed)
    assert raw_section_slice(changed.encode('utf-8'), 'agenda') == b'[2]'


def test_braces_quotes_and_unicode_escape_inside_values_do_not_confuse_scanner():
    text = '{"agenda":["a}b{c\\"d","\\u4e2d"],"roles":[{"name":"x}y{z"}],"materials":["\\u4e2d"],"promotion_plan":[],"risks":[]}'
    spans = top_level_spans(text)
    assert text[spans['agenda'][0]:spans['agenda'][1]] == '["a}b{c\\"d","\\u4e2d"]'
    changed = _splice_text(text, 'agenda', '["new"]')
    _other_slices_equal(text, changed)
    assert json.loads(changed)['roles'] == [{'name': 'x}y{z'}]


def test_tabs_extra_spaces_and_tight_colons_keep_every_other_byte():
    text = '{\t"agenda":\t[1,2],  "roles" : [ ],\n"materials" : {"a": 1},\t"promotion_plan":[], "risks": [] }'
    spans = top_level_spans(text)
    assert spans['agenda'] == (text.index('[1,2]'), text.index('[1,2]') + 5)
    changed = _splice_text(text, 'agenda', '[3,4]')
    _other_slices_equal(text, changed)
    assert changed.startswith('{\t"agenda":\t[3,4],  "roles"')
    assert json.loads(changed)['agenda'] == [3, 4]
