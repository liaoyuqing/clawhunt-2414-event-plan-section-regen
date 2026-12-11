'''入站源稿门禁：解析 → 一致性校验 → 章节区间定位，三步全过才允许做字节区间替换。

为什么要有这一层：按原始字节区间替换章节，只对「解析结果与原文一致、五个章节各有唯一
可定位区间」的文本成立。门禁把这些前提显式检查一遍，不满足就归类为 400（调用方可以
修正后重试），而不是拖到拼接阶段才抛 500；合法但排版不规范的文本（缩进宽度、制表符、
键序、\\u 转义、紧凑格式、CRLF、首尾空白）一律原样放行，读路径不做任何规范化。

三类畸形固定映射（fail-closed，绝不写入、绝不 500）：
- 重复顶层键 → 400 DUPLICATE_TOP_LEVEL_KEY；
- 根不是对象 / 非 UTF-8 / 带 BOM / JSON 语法错误 / 非有限数值 → 400 INVALID_SOURCE_DOCUMENT；
- 章节区间数量不符、区间重叠、缺章节、JSON 之后还有非空白内容 → 400 UNPARSEABLE_SOURCE_DOCUMENT。

非有限数值单列一条判据：标准库 json.loads 默认接受 Infinity / -Infinity / NaN 三个
非标准字面量，而 1e400 这类**标准**数字字面量会被解析成 inf；两者都属于「不是合法
JSON 数值」的源稿，必须在任何拼接与写库之前拒绝，否则重序列化会写出非法 JSON
（Infinity）并污染 content_text。统一 400 INVALID_SOURCE_DOCUMENT + detail.reason=non_finite_number。
'''
from __future__ import annotations

import json
import math
from typing import Any

from app.core.errors import ApiError
from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import JsonSpanError, top_level_spans

BOM_BYTES = b'\xef\xbb\xbf'


class _DuplicateKey(ValueError):
    '''object_pairs_hook 抛出的内部信号：同一对象里出现重复键。'''

    def __init__(self, key: str) -> None:
        super().__init__('duplicate key: ' + str(key))
        self.key = key


class _NonFinite(ValueError):
    '''parse_constant 抛出的内部信号：源稿出现 Infinity / -Infinity / NaN 字面量。'''

    def __init__(self, token: str) -> None:
        super().__init__('non-finite number: ' + str(token))
        self.token = token


def _reject_constant(token: str) -> None:
    '''交给 json.JSONDecoder / json.loads 的 parse_constant 钩子：非标准字面量不进解析结果。'''
    raise _NonFinite(token)


def _find_non_finite(value: Any, *, max_nodes: int = 200000) -> str | None:
    '''显式栈遍历（不递归，避免深嵌套触发 RecursionError），返回首个非有限浮点的路径。

    parse_constant 只能拦 Infinity / -Infinity / NaN 三个**字面量**；1e400 是合法 JSON
    数字字面量，json.loads 会把它解析成 inf，所以解析之后必须再扫一遍值。max_nodes
    只是给病态输入一个快速收尾上限，正常源稿远达不到。
    '''
    stack: list[tuple[Any, str]] = [(value, '')]
    seen = 0
    while stack:
        node, path = stack.pop()
        seen += 1
        if seen > max_nodes:
            return path or '/'
        if isinstance(node, float):
            if not math.isfinite(node):
                return path or '/'
            continue
        if isinstance(node, dict):
            for key, child in node.items():
                stack.append((child, path + '/' + str(key)))
        elif isinstance(node, list):
            for index, child in enumerate(node):
                stack.append((child, path + '/' + str(index)))
    return None


def _reject_non_finite(path: str) -> ApiError:
    '''非有限数值的唯一错误出口：400 INVALID_SOURCE_DOCUMENT，reason 稳定可判。'''
    return _reject(
        'INVALID_SOURCE_DOCUMENT',
        '源稿包含非有限数值（Infinity / -Infinity / NaN 或 1e400 这类溢出值），拒绝按原字节切分',
        extra={'reason': 'non_finite_number', 'path': path or '/'},
    )


def _pairs_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    '''边收边查重：任何层级出现重复键都拒绝（顶层重复会直接改变章节切分结果）。'''
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise _DuplicateKey(key)
        seen[key] = value
    return seen


def _reject(code: str, message: str, *, pos: int = 0, extra: dict[str, Any] | None = None) -> ApiError:
    '''门禁的唯一错误出口：HTTP 400，code 与 detail.code 一致，事务尚未写入任何东西。'''
    detail: dict[str, Any] = {'code': code, 'pos': pos}
    if extra:
        detail.update(extra)
    return ApiError(400, code, message, detail=detail)


def _decode(raw: bytes) -> str:
    '''字节 → 文本：先挡 BOM，再严格按 UTF-8 解码。'''
    if raw.startswith(BOM_BYTES):
        raise _reject('INVALID_SOURCE_DOCUMENT', '源稿带 BOM，拒绝按原字节切分')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise _reject('INVALID_SOURCE_DOCUMENT', '源稿不是合法 UTF-8', pos=exc.start) from exc


def _parse(text: str) -> dict[str, Any]:
    '''严格解析 + 一致性校验：raw_decode 只吃一个值，剩余部分只能是空白。'''
    # parse_constant=_reject_constant：Infinity / -Infinity / NaN 在解析阶段就被拒绝，
    # 不会作为 float('inf')/float('nan') 进入 value（否则重序列化会写出非法 JSON）。
    decoder = json.JSONDecoder(
        object_pairs_hook=_pairs_without_duplicates,
        parse_constant=_reject_constant,
    )
    # raw_decode 要求值从 idx 处开始：先跳过前导空白，尾随空白在下面单独判定。
    start = len(text) - len(text.lstrip())
    try:
        value, end = decoder.raw_decode(text, start)
    except _DuplicateKey as exc:
        if exc.key in SECTIONS:
            raise _reject(
                'DUPLICATE_TOP_LEVEL_KEY',
                '源稿出现重复顶层键：' + str(exc.key),
                extra={'key': str(exc.key)},
            ) from exc
        raise _reject(
            'INVALID_SOURCE_DOCUMENT',
            '源稿出现重复键：' + str(exc.key),
            extra={'key': str(exc.key)},
        ) from exc
    except _NonFinite as exc:
        raise _reject_non_finite('/') from exc
    except json.JSONDecodeError as exc:
        raise _reject('INVALID_SOURCE_DOCUMENT', '源稿不是合法 JSON 文本', pos=exc.pos) from exc
    if text[end:].strip():
        raise _reject('UNPARSEABLE_SOURCE_DOCUMENT', 'JSON 之后还有非空白内容', pos=end)
    # 1e400 这类标准数字字面量解析后是 inf：parse_constant 拦不到，解析后补扫一遍。
    non_finite_path = _find_non_finite(value)
    if non_finite_path is not None:
        raise _reject_non_finite(non_finite_path)
    # 第二次解析必须得到与 raw_decode 完全相同的对象：两次结果不一致说明文本有歧义。
    try:
        strict = json.loads(text, parse_constant=_reject_constant)
    except _NonFinite as exc:
        raise _reject_non_finite('/') from exc
    except json.JSONDecodeError as exc:
        raise _reject('UNPARSEABLE_SOURCE_DOCUMENT', '两次解析结果不一致', pos=exc.pos) from exc
    if strict != value:
        raise _reject('UNPARSEABLE_SOURCE_DOCUMENT', '两次解析结果不一致')
    if not isinstance(value, dict):
        raise _reject(
            'INVALID_SOURCE_DOCUMENT',
            '源稿根节点必须是 JSON 对象',
            extra={'type': type(value).__name__},
        )
    return value


def _locate(text: str, value: dict[str, Any]) -> dict[str, tuple[int, int]]:
    '''为五个章节各定位唯一区间，并校验区间之间不重叠。'''
    try:
        spans = top_level_spans(text)
    except JsonSpanError as exc:
        if exc.code == 'DUPLICATE_KEY':
            raise _reject(
                'DUPLICATE_TOP_LEVEL_KEY',
                '源稿出现重复顶层键',
                pos=exc.pos,
            ) from exc
        raise _reject(
            'UNPARSEABLE_SOURCE_DOCUMENT',
            '无法定位章节区间：' + exc.code,
            pos=exc.pos,
        ) from exc
    missing = [name for name in SECTIONS if name not in spans]
    if missing:
        raise _reject(
            'UNPARSEABLE_SOURCE_DOCUMENT',
            '源稿缺少章节，无法做区间替换',
            extra={'missing': missing},
        )
    if set(spans) != set(value):
        raise _reject(
            'UNPARSEABLE_SOURCE_DOCUMENT',
            '章节区间与解析结果不一致',
            extra={'span_keys': sorted(spans), 'value_keys': sorted(value)},
        )
    for name, (start, stop) in spans.items():
        if start < 0 or stop <= start or stop > len(text):
            raise _reject('UNPARSEABLE_SOURCE_DOCUMENT', '章节区间越界：' + name, pos=start)
    ordered = sorted(spans.values())
    for (start_a, stop_a), (start_b, stop_b) in zip(ordered, ordered[1:]):
        if start_b < stop_a:
            raise _reject('UNPARSEABLE_SOURCE_DOCUMENT', '章节区间重叠', pos=start_b)
    return spans


def gate_source_text(text: str) -> tuple[dict[str, Any], dict[str, tuple[int, int]]]:
    '''门禁入口：返回 (解析结果, 章节区间)；任何不满足前提的输入都以 400 拒绝。'''
    if not isinstance(text, str):
        raise _reject('INVALID_SOURCE_DOCUMENT', '源稿必须是文本')
    try:
        raw = text.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise _reject('INVALID_SOURCE_DOCUMENT', '源稿含无法编码为 UTF-8 的字符', pos=exc.start) from exc
    plain = _decode(raw)
    value = _parse(plain)
    spans = _locate(plain, value)
    return value, spans
