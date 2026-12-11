"""发送给模型前的 PII 脱敏：带上下文/校验位判断，避免误伤订单号等普通数字。

只有通过判定分支的值才替换：
- 身份证：18 位、含合法出生日期、GB 11643 末位校验通过；
- 手机号：1[3-9] 开头 11 位，前后不是数字，且附近不是编号/单号/批次等标签；
- 银行卡：16–19 位且 Luhn 校验通过；
- 邮箱、统一社会信用代码：保留原有形态规则（信用代码要求至少含一个大写字母）。
其余数字（订单号、金额、时间戳、批次号）逐字保留。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
ID_CHECK_CODES = '10X98765432'
PHONE_LABELS = ('编号', '单号', '批次', '订单号', '流水号', 'batch', 'Batch', 'BATCH', 'No.', 'NO.')


def _valid_id_number(value: str) -> bool:
    if len(value) != 18:
        return False
    body, last = value[:17], value[17].upper()
    if not body.isdigit():
        return False
    try:
        datetime.strptime(value[6:14], '%Y%m%d')
    except ValueError:
        return False
    total = sum(int(ch) * weight for ch, weight in zip(body, ID_WEIGHTS))
    return ID_CHECK_CODES[total % 11] == last


def _luhn(digits: str) -> bool:
    total = 0
    parity = len(digits) % 2
    for index, ch in enumerate(digits):
        number = int(ch)
        if index % 2 == parity:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


def _phone_has_label(text: str, match: re.Match[str]) -> bool:
    start, end = match.span()
    nearby = text[max(0, start - 8):start] + text[end:end + 8]
    return any(label in nearby for label in PHONE_LABELS)


def _replace(kind: str, pattern: re.Pattern[str], text: str, counts: dict[str, int],
             validator) -> str:
    def repl(match: re.Match[str]) -> str:
        if validator is not None and not validator(text, match):
            return match.group(0)
        counts[kind] = counts.get(kind, 0) + 1
        return '<' + kind + '>'

    return pattern.sub(repl, text)


PATTERNS: tuple[tuple[str, re.Pattern[str], Any], ...] = (
    ('ID', re.compile(r'(?<!\d)(\d{17}[0-9Xx])(?!\d)'),
     lambda text, m: _valid_id_number(m.group(1))),
    ('PHONE', re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)'),
     lambda text, m: not _phone_has_label(text, m)),
    ('EMAIL', re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'), None),
    ('CARD', re.compile(r'(?<!\d)(\d{16,19})(?!\d)'),
     lambda text, m: _luhn(m.group(1))),
    ('USCC', re.compile(
        r'(?<![0-9A-Z])(?=[0-9A-HJ-NPQRTUWXY]*[A-HJ-NPQRTUWXY])'
        r'[0-9A-HJ-NPQRTUWXY]{18}(?![0-9A-Z])'), None),
)


def redact_pii(text: str) -> tuple[str, dict[str, int]]:
    """把命中的 PII 替换成 <KIND>，返回 (脱敏文本, 各类型命中次数)。"""
    counts: dict[str, int] = {}
    out = text or ''
    for kind, pattern, validator in PATTERNS:
        out = _replace(kind, pattern, out, counts, validator)
    return out, counts


def redact_json(value: Any) -> tuple[Any, dict[str, int]]:
    """逐字段脱敏：字符串值单独过 redact_pii，列表/字典递归重建，键名与非字符串原样保留。

    先脱敏再 json.dumps，避免在序列化后的长字符串上做正则（可能跨字段误伤）。"""
    if isinstance(value, str):
        return redact_pii(value)
    if isinstance(value, list):
        out: list[Any] = []
        counts: dict[str, int] = {}
        for item in value:
            clean, hits = redact_json(item)
            out.append(clean)
            counts = _merge_into(counts, hits)
        return out, counts
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        total: dict[str, int] = {}
        for key, item in value.items():
            clean, hits = redact_json(item)
            result[key] = clean
            total = _merge_into(total, hits)
        return result, total
    return value, {}


def _merge_into(target: dict[str, int], hits: dict[str, int]) -> dict[str, int]:
    for kind, count in hits.items():
        target[kind] = target.get(kind, 0) + count
    return target


def merge_counts(items: Iterable[dict[str, int]]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for item in items:
        for kind, hits in item.items():
            merged[kind] = merged.get(kind, 0) + hits
    return merged
