'''规范化序列化与写入门禁：这里只定义「什么是合法入库文本」，不做章节拼接。

规则：json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False)。

读路径不做规范化：入站既有草稿按原始字节区间拼接（app/ops/splice.py），缩进宽度、
键序、转义写法不同都不报错、也不重排；assert_canonical 只在写路径对本服务自己
生成的新草稿生效，既有草稿的拼接产物改为「合法 JSON 对象且章节齐全」的弱校验
（其余章节字节不变由 splice._verify_splice 的 raw_section_slice 自检保证）。
'''
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.ops.event_plan_schema import SECTIONS
from app.ops.strict_json import strict_dumps


class CanonicalError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CanonicalDrift(CanonicalError):
    '''入库文本与 canonical_text 的字节不一致：拒绝写入，由路由层转 409。'''

    def __init__(self, message: str, *, expected_sha256: str = '', actual_sha256: str = '') -> None:
        super().__init__('CANONICAL_DRIFT', message)
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256


def canonical_text(value: Any) -> str:
    '''唯一序列化入口：确定性、可读、保留中文原文。'''
    # 走 strict_dumps（allow_nan=False）：含 inf/nan 的值不可能被「规范化」写进库，
    # 直接 502 MODEL_OUTPUT_INVALID，避免 canonical_text 自己产出非法 JSON 文本。
    return strict_dumps(value, sort_keys=True, indent=2)


def canonical_bytes(value: Any) -> bytes:
    return canonical_text(value).encode('utf-8')


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def assert_canonical(content_text: str) -> str:
    '''唯一判据：文本必须逐字节等于 canonical_text(json.loads(文本))，否则抛 CanonicalDrift。'''
    if not isinstance(content_text, str):
        raise CanonicalDrift('入库文本必须是字符串')
    try:
        value = json.loads(content_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise CanonicalDrift('入库文本不是合法 JSON') from exc
    rebuilt = canonical_text(value)
    if rebuilt != content_text:
        raise CanonicalDrift(
            '入库文本不是规范化字节：写库前必须用 canonical_text 重建',
            expected_sha256=_sha256_hex(rebuilt),
            actual_sha256=_sha256_hex(content_text),
        )
    return content_text


def is_canonical(content_text: str) -> bool:
    '''非抛异常探针：既有草稿是否已是规范化字节。

    只用来决定写路径要不要做整份 canonical 断言；读路径从不据此拒绝请求。
    '''
    try:
        assert_canonical(content_text)
    except CanonicalDrift:
        return False
    return True


def assert_well_formed(content_text: str) -> str:
    '''弱判据：合法 JSON 对象且五个章节键齐全（既有草稿拼接产物用）。

    入站草稿不是 canonical 排版时，拼接产物保留源稿的缩进/键序/转义写法，
    不能按 canonical_text 重建；此时写库只守这一条，其余章节字节不变仍由
    splice._verify_splice 的 raw_section_slice 自检保证。'''

    if not isinstance(content_text, str):
        raise CanonicalDrift('入库文本必须是字符串')
    try:
        value = json.loads(content_text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise CanonicalDrift('入库文本不是合法 JSON') from exc
    if not isinstance(value, dict):
        raise CanonicalDrift('入库文本必须是 JSON 对象')
    missing = [name for name in SECTIONS if name not in value]
    if missing:
        raise CanonicalDrift('入库文本缺少章节：' + ','.join(missing))
    return content_text


def canonical_section_bytes(content: dict[str, Any], section: str) -> bytes:
    if not isinstance(content, dict) or section not in content:
        raise CanonicalError('SECTION_NOT_FOUND', '内容没有章节：' + section)
    return canonical_bytes(content[section])


def section_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def section_hashes(content: dict[str, Any]) -> dict[str, str]:
    return {name: section_sha256(content.get(name)) for name in SECTIONS}


def persist_content(
    session: Session,
    draft: Any,
    content_text: str,
    *,
    require_canonical: bool = True,
) -> str:
    '''唯一写入口：写前校验入参，flush 后回读再校验，任一步不一致抛 CanonicalDrift。

    require_canonical=True（默认）：本服务自己生成的新草稿，整份文本必须逐字节等于
    canonical_text(json.loads(文本))，写前与回读各校验一次。
    require_canonical=False：源草稿是入站既有草稿、排版不是 canonical（缩进宽度/键序/
    转义写法不同），拼接产物必须保留源排版才能保证其余章节逐字节不变；此时只校验
    「合法 JSON 对象且章节齐全」，不重建整份文本，也不因排版差异报错。
    '''
    check = assert_canonical if require_canonical else assert_well_formed
    check(content_text)
    draft.content_text = content_text
    draft.content = json.loads(content_text)
    session.add(draft)
    session.flush()
    session.expire(draft, ['content_text'])
    check(draft.content_text)
    return draft.content_text


def unchanged_sections(current_content: dict[str, Any], new_content: dict[str, Any]) -> list[str]:
    return [
        name for name in SECTIONS
        if canonical_bytes(current_content.get(name)) == canonical_bytes(new_content.get(name))
    ]


def draft_text(draft: Any) -> str:
    '''读取草稿原文：新数据只认 content_text；旧数据现场规范化一次。'''
    text = getattr(draft, 'content_text', None)
    return text if isinstance(text, str) else canonical_text(draft.content)
