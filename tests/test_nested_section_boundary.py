# 「章节内嵌对象/数组」边界用例（r45 判词 2 的可执行对照）。
#
# 区间定位走标准库：键用 json.decoder.scanstring，值用 json.JSONDecoder().raw_decode 定位
# 结束位置并做边界校验；字符串里的 { } [ ] 与转义引号由解析器消费，嵌套对象/数组整体属于
# 同一区间（旧自研状态机只在 tests/reference_json_spans.py 作差分对照）。断言依据：
# A. 非目标章节的值本身是深层嵌套对象/数组时，重写 agenda 后其余 4 章节的
#    raw_section_slice 与 sha256 逐字节相等、目标区间之外的字节一个不动；
# B. 模型给出的新章节值里带 { } [ ] 与转义引号时，格式化写出后仍能 json.loads 回读成
#    同一个对象（引号/括号被正确转义，而不是把结构写坏）。
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Callable

import pytest

from app.models import OpsEventPlanDraft
from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice
from app.ops.strict_json import strict_dumps
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

KEPT = tuple(name for name in SECTIONS if name != 'agenda')
QUOTE = chr(34)
BACKSLASH = chr(92)
NEWLINE = chr(10)


def _deep_object() -> Any:
    '''对象套对象再套数组：最后一层是含括号的字符串。'''
    return {
        'risk': '嵌套对象让「值边界」不是一眼能数清的',
        'likelihood': '中',
        'mitigation': '逐层演练并留痕',
        'detail': {
            'layer1': {
                'layer2': {
                    'layer3': [
                        {'level': 3, 'tags': ['{', '}', '[', ']'], 'note': '字符串里的括号不是边界'},
                        {'level': 4, 'payload': {'deepest': ['a{b}c', '[d]', 'e]f[g']}},
                    ],
                },
            },
        },
    }


def _nested_arrays() -> Any:
    '''数组套数组再套对象：切片必须消费整棵子树，不能在第一个 ']' 处停下。'''
    return [
        [{'outer': [[1, 2], [3, {'inner': ['x]', '[y]']}]]}],
        '[]',
        '{}',
        [['[[[]]]']],
    ]


def _escaped_quotes() -> Any:
    '''转义引号与反斜杠都在值里：它们是转义序列，不是结构字符。'''
    tricky = (
        'he said: ' + QUOTE + 'quoted' + QUOTE
        + ' 然后是反斜杠 ' + BACKSLASH
        + ' 与成对 ' + BACKSLASH + QUOTE
    )
    return [
        {'risk': tricky, 'mitigation': '转义引号与反斜杠都被序列化成转义序列，不参与边界判断'},
        {'risk': '文本里的 JSON 片段: ' + '{"a": 1}' + ' 与 ' + '[1, 2]'},
        {'risk': '含换行' + NEWLINE + '与制表符的字面量', 'mitigation': '控制字符同样只算字符串内容'},
    ]


def _bracket_soup() -> Any:
    '''值里全是括号与引号：最容易把「找下一个闭括号」式切片切歪的样本。'''
    return {
        'risk': '{[(' + QUOTE + '成对括号' + QUOTE + ')]}',
        'detail': ['}{', '][', QUOTE + '{' + QUOTE, '{"k": [1, {"n": "]}"}]}'],
        'note': '字符串内容本身长得像 JSON，但不是结构',
    }


CASES: list[tuple[str, Callable[[], Any]]] = [
    ('deep_nested_object', _deep_object),
    ('nested_arrays', _nested_arrays),
    ('escaped_quotes', _escaped_quotes),
    ('bracket_soup', _bracket_soup),
]


def _source_with_risks(value: Any) -> tuple[dict[str, Any], str]:
    '''把嵌套值放进 risks（非目标章节），返回 (内容对象, 规范化文本)。'''
    content = json.loads(json.dumps(SAMPLE_CONTENT, ensure_ascii=False))
    content['risks'] = value
    text = json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True)
    return content, text


@pytest.mark.parametrize('label,builder', CASES, ids=[case[0] for case in CASES])
def test_nested_section_value_keeps_other_sections_bytes(client, draft_factory, db, label, builder):
    value = builder()
    content, source = _source_with_risks(value)
    source_bytes = source.encode('utf-8')
    # 单元级先钉一次：risks 的切片是一段**完整** JSON 值，能独立回读成原值。
    slice_bytes = raw_section_slice(source_bytes, 'risks')
    assert json.loads(slice_bytes.decode('utf-8')) == value, label
    assert len(slice_bytes) < len(source_bytes), label
    spans = top_level_spans(source)
    assert set(SECTIONS) <= set(spans), (label, sorted(spans))
    draft = draft_factory(status='pending_review', content=content, content_text=source)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '章节值深层嵌套时重写议程'})
    assert resp.status_code == 202, (label, resp.text)
    body = resp.json()
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None, label
    after = child.content_text
    # 1) 目标章节整段替换：新切片可回读成接口返回的新值，且与原值不同。
    old_start, old_end = spans['agenda']
    new_spans = top_level_spans(after)
    new_start, new_end = new_spans['agenda']
    assert json.loads(after[new_start:new_end]) == body['content']['agenda'], label
    assert after[new_start:new_end] != source[old_start:old_end], label
    # 2) 目标区间之外的字符一个不动（前缀 + 后缀逐字符比较）。
    assert after[:new_start] == source[:old_start], label
    assert after[new_end:] == source[old_end:], label
    # 3) 其余 4 章节的原始字节区间与 sha256 完全相等。
    kept_ok = 0
    for name in KEPT:
        left = raw_section_slice(source_bytes, name)
        right = raw_section_slice(after.encode('utf-8'), name)
        assert left == right, (label, name)
        assert hashlib.sha256(left).hexdigest() == hashlib.sha256(right).hexdigest(), (label, name)
        assert json.loads(right.decode('utf-8')) == json.loads(left.decode('utf-8')), (label, name)
        kept_ok += 1
    # 4) 嵌套值本身在新稿里原样保留，产物可回读、可严格重序列化。
    parsed = json.loads(after)
    assert parsed['risks'] == value, label
    assert json.loads(strict_dumps(parsed, indent=2, sort_keys=True)) == parsed, label
    print(
        f'NESTED {label} kept_byte_identical={kept_ok}/4 target_replaced=True'
    )


def test_model_value_with_brackets_and_quotes_round_trips(client, draft_factory, db, app_state):
    '''模型给的新值含 { } [ ] 与转义引号：写出后仍是一个合法 JSON 值，能原样回读。'''
    draft = draft_factory(status='pending_review')
    new_agenda = json.loads(json.dumps(SAMPLE_CONTENT['agenda'], ensure_ascii=False))
    new_agenda[0]['title'] = '圆桌{讨论}[2026] 与' + QUOTE + '引号' + QUOTE
    new_agenda[0]['purpose'] = '括号' + '{}[]' + '与引号' + QUOTE + '都在字符串里'
    app_state.model_gateway.forced_outputs['agenda'] = {'agenda': new_agenda}
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程标题里带括号与引号'})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body['content']['agenda'] == new_agenda, body['content']['agenda']
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    text = child.content_text
    start, end = top_level_spans(text)['agenda']
    assert json.loads(text[start:end]) == new_agenda
    assert json.loads(strict_dumps(json.loads(text), indent=2, sort_keys=True))['agenda'] == new_agenda
    source_bytes = draft.content_text.encode('utf-8')
    kept_ok = 0
    for name in KEPT:
        left = raw_section_slice(source_bytes, name)
        right = raw_section_slice(text.encode('utf-8'), name)
        assert left == right, name
        assert hashlib.sha256(left).hexdigest() == hashlib.sha256(right).hexdigest(), name
        kept_ok += 1
    print(f'NESTED model_value_brackets kept_byte_identical={kept_ok}/4 target_replaced=True')
