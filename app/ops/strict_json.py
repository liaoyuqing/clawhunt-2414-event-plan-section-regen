'''严格序列化：把值写成 JSON 文本的唯一出口。

标准库 json.dumps 默认 allow_nan=True，会把 float('inf')/float('nan') 写成
Infinity / -Infinity / NaN——这三个字面量不是 RFC 8259 合法 JSON，而 Python 的
json.loads 恰好能把它们读回来，于是「写出去非法、读回来正常」的漏洞会一路穿过
自检、拼装与回读断言。一旦模型给出非有限浮点（含 1e400 这类标准数字字面量在
解析后溢出成 inf 的情况），序列化就会把非法 JSON 写进 content_text，污染下游
任何严格解析器（浏览器 JSON.parse、Go/Rust 的 JSON 库、日志采集器都会报错）。

因此所有把**值**序列化成文本的位置统一走 strict_dumps：
- app/ops/json_spans.py::format_value_like_span（缩进保形的值序列化）
- app/ops/json_spans.py::dumps_compact（紧凑值序列化）
- app/ops/splice.py::canonical_bytes / raw_content_bytes（章节字节与整稿字节）
- app/ops/canonical.py::canonical_text（唯一规范化序列化入口）
- app/ops/service.py::build_prompt_context（进提示词前的草稿文本）

契约：allow_nan=False；命中非有限数值抛 ApiError(502 MODEL_OUTPUT_INVALID,
detail.reason=non_finite_number)，调用方不再有机会把 Infinity 写进库。
'''
from __future__ import annotations

import json
from typing import Any

from app.core.errors import ApiError

NON_FINITE_REASON = 'non_finite_number'
NOT_SERIALIZABLE_REASON = 'not_serializable'


def _reason(exc: ValueError) -> str:
    '''把 json.dumps 的 ValueError 归成稳定原因码（只用于 detail，不参与分支）。'''
    if 'Out of range float' in str(exc):
        return NON_FINITE_REASON
    return NOT_SERIALIZABLE_REASON


def strict_dumps(value: Any, *, ensure_ascii: bool = False, **kwargs: Any) -> str:
    '''json.dumps 的严格版本：allow_nan=False，非有限数值一律 502，绝不返回文本。

    调用方可以传 indent / sort_keys / separators 等排版参数；ensure_ascii 与
    allow_nan 由本函数统一决定，调用方传进来的 allow_nan 会被丢弃——
    否则 allow_nan=True 又能让 Infinity 流出去。
    '''
    kwargs.pop('allow_nan', None)
    try:
        return json.dumps(value, ensure_ascii=ensure_ascii, allow_nan=False, **kwargs)
    except ValueError as exc:
        raise ApiError(
            502,
            'MODEL_OUTPUT_INVALID',
            '值无法序列化成合法 JSON，已拒绝写入（非有限数值或不可序列化类型）',
            detail={'reason': _reason(exc), 'error': str(exc)},
        ) from exc


def is_json_serializable(value: Any) -> bool:
    '''只做判定、不写库：供测试与自检确认某份内容能安全序列化。'''
    try:
        strict_dumps(value)
    except ApiError:
        return False
    return True
