'''旧自研扫描器的对照参考实现：只给差分测试用，业务代码不得 import。

这是 r49 之前 app/ops/json_spans.py 的逐字符状态机（_scan_string / _scan_number /
_scan_literal / _scan_value / _scan_object / _scan_array），原文整体搬到这里保留，
用来给标准库实现（scanstring + raw_decode）做逐区间差分对照。
错误类型复用 app.ops.json_spans.JsonSpanError，两边抛出的 code 可直接比较。
'''
from __future__ import annotations

import json
import re
from typing import Any

from app.ops.json_spans import JsonSpanError

WHITESPACE = ' \t\r\n'
HEX = frozenset('0123456789abcdefABCDEF')
# 严格 JSON 数字文法；匹配后还要由 _scan_number 校验后继字符边界。
NUMBER_RE = re.compile(r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?')
MAX_NESTING = 512
# 匹配一个真正的 JSON \uXXXX 转义：前面必须是偶数个反斜杠（含 0 个）。
UNICODE_ESCAPE_RE = re.compile(r'(?<!\\)(?:\\\\)*\\u[0-9a-fA-F]{4}')


def _no_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    '''json.loads 的前置校验钩子：任意层级出现重复键都抛 JsonSpanError。'''
    seen: set[str] = set()
    for key, value in pairs:
        if key in seen:
            _fail('DUPLICATE_KEY', 'JSON 对象键重复', 0)
        seen.add(key)
    return dict(pairs)


def _reject_duplicate_keys(text: str) -> None:
    '''先跑标准库解析，只把重复键变成稳定错误；其它畸形交给逐字符扫描器给精确位置。'''
    try:
        json.loads(text, object_pairs_hook=_no_dup_keys)
    except JsonSpanError:
        raise
    except (json.JSONDecodeError, ValueError):
        # 语法错误由下面的扫描器按 INVALID_* 细分；这里不抢它的错误码。
        return


def _fail(code: str, message: str, pos: int) -> None:
    raise JsonSpanError(code, message, pos)


def _skip_ws(text: str, i: int) -> int:
    n = len(text)
    while i < n and text[i] in WHITESPACE:
        i += 1
    return i


def _scan_string(text: str, i: int) -> int:
    '''从开引号扫到闭引号之后；转义与 \\uXXXX 在这里校验。'''
    n = len(text)
    if i >= n or text[i] != '"':
        _fail('INVALID_STRING', '期望字符串开引号', i)
    i += 1
    while i < n:
        ch = text[i]
        if ch == '"':
            return i + 1
        if ch == '\\':
            i += 1
            if i >= n:
                _fail('UNTERMINATED_STRING', '字符串在转义符后结束', i)
            esc = text[i]
            if esc == 'u':
                for k in range(1, 5):
                    if i + k >= n or text[i + k] not in HEX:
                        _fail('INVALID_ESCAPE', '\\u 后必须是 4 个十六进制字符', i)
                i += 5
            elif esc in '"\\/bfnrt':
                i += 1
            else:
                _fail('INVALID_ESCAPE', '非法转义字符', i)
            continue
        if ord(ch) < 0x20:
            _fail('CONTROL_CHAR_IN_STRING', '字符串内出现未转义控制字符', i)
        i += 1
    _fail('UNTERMINATED_STRING', '字符串没有闭引号', i)


def _scan_number(text: str, i: int) -> int:
    match = NUMBER_RE.match(text, i)
    if not match:
        _fail('INVALID_NUMBER', '数字格式不合法', i)
    end = match.end()
    if end < len(text) and text[end] not in WHITESPACE + ',]}':
        _fail('INVALID_NUMBER', '数字后出现非法字符', end)
    return end


def _scan_literal(text: str, i: int, token: str) -> int:
    if not text.startswith(token, i):
        _fail('INVALID_LITERAL', '非法字面量', i)
    end = i + len(token)
    if end < len(text) and text[end] not in WHITESPACE + ',]}':
        _fail('INVALID_LITERAL', '字面量后出现非法字符', end)
    return end


def _scan_value(text: str, i: int, depth: int = 0) -> int:
    if depth > MAX_NESTING:
        _fail('NESTING_TOO_DEEP', 'JSON 嵌套超过上限', i)
    if i >= len(text):
        _fail('UNEXPECTED_END', 'JSON 值缺失', i)
    ch = text[i]
    if ch == '"':
        return _scan_string(text, i)
    if ch == '{':
        return _scan_object(text, i, depth + 1)
    if ch == '[':
        return _scan_array(text, i, depth + 1)
    if ch == 't':
        return _scan_literal(text, i, 'true')
    if ch == 'f':
        return _scan_literal(text, i, 'false')
    if ch == 'n':
        return _scan_literal(text, i, 'null')
    if ch == '-' or ('0' <= ch <= '9'):
        return _scan_number(text, i)
    _fail('INVALID_VALUE', '非法 JSON 值', i)


def _scan_object(text: str, i: int, depth: int, on_member=None) -> int:
    # depth 语义：根对象是 1；_scan_value 进入嵌套对象/数组时把 depth 加 1。
    # 只有根层（depth == 1）会把键交给 on_member 收集；嵌套层不传 on_member，
    # 因此嵌套对象里即使出现与顶层同名的键，也只在 _scan_object 内部被消费。
    n = len(text)
    i = _skip_ws(text, i + 1)
    if i < n and text[i] == '}':
        return i + 1
    while True:
        if i >= n or text[i] != '"':
            _fail('INVALID_OBJECT', '对象键必须是字符串', i)
        key_start = i
        i = _scan_string(text, i)
        key = _decode_key(text, key_start, i)
        i = _skip_ws(text, i)
        if i >= n or text[i] != ':':
            _fail('MISSING_COLON', '对象键后缺少冒号', i)
        i = _skip_ws(text, i + 1)
        value_start = i
        i = _scan_value(text, i, depth)
        if on_member is not None and depth == 1:
            on_member(key, key_start, value_start, i)
        i = _skip_ws(text, i)
        if i >= n:
            _fail('UNTERMINATED_OBJECT', '对象没有闭括号', i)
        if text[i] == ',':
            i = _skip_ws(text, i + 1)
            if i < n and text[i] == '}':
                _fail('TRAILING_COMMA', '对象尾随逗号', i)
            continue
        if text[i] == '}':
            return i + 1
        _fail('MISSING_COMMA', '对象成员之间缺少逗号', i)


def _scan_array(text: str, i: int, depth: int) -> int:
    n = len(text)
    i = _skip_ws(text, i + 1)
    if i < n and text[i] == ']':
        return i + 1
    while True:
        i = _scan_value(text, i, depth)
        i = _skip_ws(text, i)
        if i >= n:
            _fail('UNTERMINATED_ARRAY', '数组没有闭括号', i)
        if text[i] == ',':
            i = _skip_ws(text, i + 1)
            if i < n and text[i] == ']':
                _fail('TRAILING_COMMA', '数组尾随逗号', i)
            continue
        if text[i] == ']':
            return i + 1
        _fail('MISSING_COMMA', '数组元素之间缺少逗号', i)


def _decode_key(text: str, start: int, end: int) -> str:
    try:
        key = json.loads(text[start:end])
    except json.JSONDecodeError as exc:
        _fail('INVALID_KEY', '对象键不是合法 JSON 字符串', start)
        raise AssertionError from exc
    if not isinstance(key, str):
        _fail('INVALID_KEY', '对象键不是字符串', start)
    return key


def top_level_spans_reference(text: str) -> dict[str, tuple[int, int]]:
    '''返回顶层对象每个键的值在 text 中的 [start, end) 字符区间。

    值区间的首尾都不含周围的空白；text[start:end] 就是该值原始文本。
    非对象根、重复键、尾随数据、任何畸形 JSON 都抛 JsonSpanError。

    边界语义（章节内嵌对象/数组）：区间的结束位置由**括号深度**决定，只有深度回到
    根对象那一层时的 ',' 或 '}' 才算边界。因此章节值内部的对象/数组（任意深度）、
    以及字符串里出现的 `{ } [ ]` 与转义引号 `\\"` 都不会被误判成区间边界——
    字符串内的括号只走 _scan_string 的转义分支，不参与深度计数。
    '''
    if not isinstance(text, str):
        _fail('NOT_TEXT', '输入必须是 str', 0)
    # 前置校验：嵌套对象里的重复键也必须在进入业务前被拒绝。
    _reject_duplicate_keys(text)
    n = len(text)
    i = _skip_ws(text, 0)
    if i >= n or text[i] != '{':
        _fail('NOT_OBJECT', '根节点必须是 JSON 对象', i)
    spans: dict[str, tuple[int, int]] = {}
    def collect(key: str, key_start: int, value_start: int, value_end: int) -> None:
        # 只有 _scan_object 在 depth == 1 时才调用这里；嵌套同名键不会到达。
        if key in spans:
            _fail('DUPLICATE_KEY', '顶层键重复', key_start)
        spans[key] = (value_start, value_end)
    # 根对象固定 depth=1；收集回调只由根层触发（见 _scan_object 的 depth 注释）。
    i = _scan_object(text, i, 1, collect)
    i = _skip_ws(text, i)
    if i != n:
        _fail('TRAILING_DATA', 'JSON 对象后还有多余字符', i)
    return spans
