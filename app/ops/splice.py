'''章节拼装器：只替换目标章节，其余章节由系统按字节原样拷贝（不经模型）。

拷贝语义用 JSON round-trip 深拷贝，保证序列化结果与源逐字节一致；
并为每个章节算 sha256，便于测试做哈希级断言而不是「看起来没变」。
'''
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import JsonSpanError, splice_raw_bytes, top_level_spans
from app.ops.strict_json import strict_dumps


def canonical_bytes(value: Any) -> bytes:
    '''章节的规范化序列化：sort_keys + 固定分隔符，保证同样内容同样字节。'''
    return strict_dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8')


def raw_content_bytes(content: dict[str, Any]) -> bytes:
    '''写入时的原始字节序列：不排序键，保留 dict 的插入顺序。'''
    return strict_dumps(content, separators=(',', ':')).encode('utf-8')


def draft_raw_bytes(draft: Any) -> bytes:
    '''草稿的原文文本字节：优先 TEXT 列 content_text，绝不重新序列化。

    兼容旧数据（content_text 为空）时才退回一次序列化；新写入的草稿都带原文。
    '''
    text = getattr(draft, 'content_text', None)
    if text is not None:
        return text.encode('utf-8')
    return raw_content_bytes(draft.content)


def raw_section_slice(raw: bytes, section: str) -> bytes:
    r'''从整份 content 的原始字节里切出某个章节自身的字节（不重新序列化）。

    切分交给 json_spans.top_level_spans：它自己处理字符串转义、嵌套括号、
    任意 JSON 空白与逗号，并对越界/缺键给出 JsonSpanError，而不是 IndexError/KeyError。

    实现说明（为什么章节内嵌对象/数组不会切歪）：
    1) 区间定位交给标准库：键用 json.decoder.scanstring，值用 json.JSONDecoder().raw_decode
       定位结束位置，再做边界校验（值后只能是空白 , } ] 或文本末尾）；不自研字符状态机；
    2) 字符串转义（引号/反斜杠转义、\uXXXX）与字符串里的 { } [ ] 全部由标准库解析器消费，
       不参与根层的逗号/冒号分支判定；
    3) 嵌套对象/数组由标准库整体消费到匹配的闭括号，任意深度因此属于同一个区间，区间终点
       是**根层**的 ',' 或 '}'；旧自研状态机只保留在 tests/reference_json_spans.py
       作差分对照（tests/test_json_spans_reference_parity.py 对每种排版断言逐区间全等）；
    4) 返回的 text[start:end] 是一段完整 JSON 值，可独立 json.loads 回读，与「整份文档里
       该章节的值」逐字节相同（不做任何空白/键序归一化）。
    因此「其余 4 章节字节完全不变」是构造性的：拼接只替换目标区间，别的区间从未被读写。
    '''
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise JsonSpanError('INVALID_UTF8', '原始 content 不是合法 UTF-8', exc.start) from exc
    spans = top_level_spans(text)
    span = spans.get(section)
    if span is None:
        raise JsonSpanError('SECTION_NOT_FOUND', '原始 content 没有章节：' + section, 0)
    start, end = span
    if start < 0 or end < start or end > len(text):
        raise JsonSpanError('INVALID_SPAN', '扫描器返回越界区间', start)
    return text[start:end].encode('utf-8')


def section_byte_sha256(raw: bytes, section: str) -> str:
    '''章节自身字节区间的 sha256：直接对源字节取哈希，不经过反序列化。'''
    return hashlib.sha256(raw_section_slice(raw, section)).hexdigest()


class SpliceVerificationFailed(RuntimeError):
    '''拼接结果自检失败：fail-closed，调用方必须拒绝写入。'''

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _verify_splice(raw: bytes, new_raw: bytes, section: str, section_value: Any) -> None:
    '''四道自检，任一失败抛 SpliceVerificationFailed。

    ① 解析后的整份对象必须等于「原对象深拷贝 + 只替换目标章节」（标准库 json）；
    ② 其余章节的原始字节区间必须逐字节相等（章节级判据）；
    ③ 目标章节区间之外的**所有**字节必须前缀/后缀恒等（文档级判据）：
       去掉 source_raw 的目标区间与 new_raw 的目标区间后，两段文本逐字节相同；
    ④ 对结果再做一次同值替换必须得到完全相同的字节（幂等）。

    ② 与 ③ 是两条独立判据：② 只覆盖五个已知章节，③ 连章节之间的逗号/空白、
    未知顶层键与文档首尾都算进去；任一失败都不得写入。
    '''
    try:
        original = json.loads(raw.decode('utf-8'))
        updated = json.loads(new_raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpliceVerificationFailed('SPLICE_NOT_JSON', '拼接结果不是合法 JSON') from exc
    expected = copy.deepcopy(original)
    expected[section] = copy.deepcopy(section_value)
    if updated != expected:
        raise SpliceVerificationFailed('SPLICE_CONTENT_MISMATCH', '拼接结果与原稿 + 新章节不一致')
    compare_unchanged_sections(raw, new_raw, section)
    assert_outside_target_identical(raw, new_raw, section)
    try:
        again = splice_raw_bytes(new_raw, section, section_value)
    except JsonSpanError as exc:
        raise SpliceVerificationFailed('SPLICE_NOT_IDEMPOTENT', '二次替换无法完成') from exc
    if again != new_raw:
        raise SpliceVerificationFailed('SPLICE_NOT_IDEMPOTENT', '二次同值替换改变了字节')


def assert_outside_target_identical(source_raw: bytes, new_raw: bytes, target: str) -> None:
    '''文档级判据：目标章节区间之外的所有字节必须前缀/后缀恒等。

    做法（与 compare_unchanged_sections 的章节切片相互独立）：
    1) 两份文本各自定位目标章节的值区间 [start, end)；
    2) 断言 source_raw[:start] == new_raw[:start']（目标之前逐字节相同）；
    3) 断言 source_raw[end:] == new_raw[end':]（目标之后逐字节相同）。

    比「其余章节切片相等」更强：章节之间的逗号与空白、未知顶层键、文档首尾
    也都在比较范围内，且不依赖 SECTIONS 这张白名单；拼接若误碰任何区间外字节，
    这里会带着 sha256 前缀直接失败。
    '''
    try:
        source_text = source_raw.decode('utf-8')
        new_text = new_raw.decode('utf-8')
        source_span = top_level_spans(source_text).get(target)
        new_span = top_level_spans(new_text).get(target)
    except UnicodeDecodeError as exc:
        raise SpliceVerificationFailed('SPLICE_OUTSIDE_TARGET_INVALID', '目标区间之外的前缀/后缀校验无法解码') from exc
    except JsonSpanError as exc:
        raise SpliceVerificationFailed('SPLICE_OUTSIDE_TARGET_INVALID', '目标区间之外的前缀/后缀校验无法定位：' + target) from exc
    if source_span is None or new_span is None:
        raise SpliceVerificationFailed('SPLICE_OUTSIDE_TARGET_INVALID', '源稿或新稿缺少目标章节：' + target)
    source_start, source_end = source_span
    new_start, new_end = new_span
    source_prefix, new_prefix = source_text[:source_start], new_text[:new_start]
    source_suffix, new_suffix = source_text[source_end:], new_text[new_end:]
    if source_prefix != new_prefix:
        raise SpliceVerificationFailed(
            'SPLICE_OUTSIDE_TARGET_CHANGED',
            '目标章节之前的字节发生变化：before=' + hashlib.sha256(source_prefix.encode('utf-8')).hexdigest()[:16]
            + ' after=' + hashlib.sha256(new_prefix.encode('utf-8')).hexdigest()[:16],
        )
    if source_suffix != new_suffix:
        raise SpliceVerificationFailed(
            'SPLICE_OUTSIDE_TARGET_CHANGED',
            '目标章节之后的字节发生变化：before=' + hashlib.sha256(source_suffix.encode('utf-8')).hexdigest()[:16]
            + ' after=' + hashlib.sha256(new_suffix.encode('utf-8')).hexdigest()[:16],
        )


def compare_unchanged_sections(source_raw: bytes, new_raw: bytes, target: str) -> dict[str, str]:
    '''逐字节比对未变更章节：源稿切片与拼接后切片必须完全相同，不等即 fail-closed。

    这是 AC1「其余 4 章节与原草稿逐字节一致」的可执行判据，与写路径断言强弱无关：
    比的是两份文本里同一章节的原始字节区间，不做 JSON 归一化、不重新序列化、
    也不依赖整份文本是否是 canonical 排版。

    返回 {章节: 新稿该章节字节的 sha256}，供响应字段与取证直接引用；
    任一切片缺失或字节不等都抛 SpliceVerificationFailed，调用方必须拒绝写入。
    '''
    report: dict[str, str] = {}
    for name in SECTIONS:
        if name == target:
            continue
        try:
            before = raw_section_slice(source_raw, name)
            after = raw_section_slice(new_raw, name)
        except JsonSpanError as exc:
            raise SpliceVerificationFailed(
                'SPLICE_OTHER_SECTION_INVALID', '未变更章节无法切片：' + name
            ) from exc
        if before != after:
            raise SpliceVerificationFailed(
                'SPLICE_OTHER_SECTION_CHANGED',
                '未变更章节字节发生变化：' + name
                + ' before=' + hashlib.sha256(before).hexdigest()
                + ' after=' + hashlib.sha256(after).hexdigest(),
            )
        report[name] = hashlib.sha256(after).hexdigest()
    return report


def splice_raw_text(raw: bytes, section: str, section_value: Any) -> str:
    '''字节级拼接后自检，返回原文文本：未替换章节保留源字节（缩进/空格/转义/键序都不动）。'''
    if section not in SECTIONS:
        raise KeyError(section)
    if isinstance(section_value, dict) and set(section_value) == {section}:
        section_value = section_value[section]
    new_raw = splice_raw_bytes(raw, section, section_value)
    _verify_splice(raw, new_raw, section, section_value)
    return new_raw.decode('utf-8')


def splice_raw_content(raw: bytes, section: str, section_value: Any) -> dict[str, Any]:
    '''字节级拼接后自检再 loads：未替换章节保留源字节（缩进/空格/转义/键序都不动）。'''
    return json.loads(splice_raw_text(raw, section, section_value))


def section_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def section_hashes(content: dict[str, Any]) -> dict[str, str]:
    return {name: section_sha256(content.get(name)) for name in SECTIONS}


def splice_section(current_content: dict[str, Any], section: str, section_value: Any) -> dict[str, Any]:
    '''返回当前稿的副本，只有 section 被替换；其余章节原样拷贝。

    - 源对象 current_content 不被修改（调用方可事后比对，证明原草稿未变）；
    - 新对象里其余章节的 canonical bytes 与源完全一致。
    '''
    if section not in SECTIONS:
        raise KeyError(section)
    # 幂等：既接受已解包的章节值（list），也接受网关原样返回的 {section: [...]}，
    # 两种入参得到完全相同的 new_content，因此调用方永远不可能造成嵌套。
    if isinstance(section_value, dict) and set(section_value) == {section}:
        section_value = section_value[section]
    new_content = copy.deepcopy(current_content)
    new_content[section] = copy.deepcopy(section_value)
    return new_content


def unchanged_sections(current_content: dict[str, Any], new_content: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for name in SECTIONS:
        if canonical_bytes(current_content.get(name)) == canonical_bytes(new_content.get(name)):
            out.append(name)
    return out
