'''顶层 JSON 区间定位：交给标准库解析器，不自研字符状态机。

定位只用三件标准库工具（评审要求，不再自己数括号/写转义状态机）：
- json.decoder.scanstring：从开引号处扫出键，转义与 \\uXXXX 由标准库校验；
- json.JSONDecoder().raw_decode：从值的起点解析出值对象，并返回值结束位置；
- json.loads：重复键前置校验与「替换后仍是合法 JSON」的回读验证。

raw_decode 对数字是宽松的：`1e` / `1-2` / `01` / `1.` 都会先解出 1 并停在非法字符处，
`truex` 会解出 True 并停在 x。所以拿到结束位置之后必须单独校验边界：
值结束位置之后的第一个非空白字符只能是 `,`、`}`、`]` 或文本末尾；否则按
INVALID_NUMBER / INVALID_LITERAL / INVALID_VALUE 拒绝。这条边界校验是标准库定位之外
唯一的补充，不参与「值从哪里开始往下读」的判断。

解析失败统一抛 JsonSpanError（带稳定 code），不把 IndexError/KeyError/RecursionError
漏给调用方。旧的自研扫描器保留在 tests/reference_json_spans.py 作对照参考实现，
由 tests/test_json_spans_reference_parity.py 做差分比对。
'''
from __future__ import annotations

import json
import re
from typing import Any

from app.ops.strict_json import strict_dumps

WHITESPACE = ' \t\r\n'
# 值结束位置之后允许出现的后继字符：JSON 结构分隔符；文本末尾由 end >= len(text) 覆盖。
VALUE_FOLLOWERS = WHITESPACE + ',]}'
# 匹配一个真正的 JSON \uXXXX 转义：前面必须是偶数个反斜杠（含 0 个）。
UNICODE_ESCAPE_RE = re.compile(r'(?<!\\)(?:\\\\)*\\u[0-9a-fA-F]{4}')


class JsonSpanError(ValueError):
    '''JSON 结构不合法或请求的键不存在；code 供调用方分支，pos 是出错的字符位置。'''

    def __init__(self, code: str, message: str, pos: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.pos = pos

    def __str__(self) -> str:
        return self.code + ': ' + str(self.args[0]) + ' (pos=' + str(self.pos) + ')'


def _fail(code: str, message: str, pos: int) -> None:
    raise JsonSpanError(code, message, pos)


class _NonStandardConstant(ValueError):
    '''parse_constant 钩子的内部信号：NaN / Infinity / -Infinity 不是合法 JSON。'''


def _reject_constant(token: str) -> None:
    raise _NonStandardConstant(token)


# 单个复用实例无状态：raw_decode 只读。parse_constant 让非标准字面量在这里就失败，
# 而不是把 float('nan') 当成合法值交给业务。
_DECODER = json.JSONDecoder(parse_constant=_reject_constant)


def _no_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    '''json.loads 的前置校验钩子：任意层级出现重复键都抛 JsonSpanError。'''
    seen: set[str] = set()
    for key, value in pairs:
        if key in seen:
            _fail('DUPLICATE_KEY', 'JSON 对象键重复', 0)
        seen.add(key)
    return dict(pairs)


def _reject_duplicate_keys(text: str) -> None:
    '''标准库整体解析一遍，只把重复键变成稳定错误；其它畸形由逐值定位给出精确位置。'''
    try:
        json.loads(text, object_pairs_hook=_no_dup_keys)
    except JsonSpanError:
        raise
    except (_NonStandardConstant, json.JSONDecodeError, ValueError):
        # 语法错误/非标准字面量由下面的逐值定位细分错误码；这里不抢它的判词。
        return


def _skip_ws(text: str, i: int) -> int:
    n = len(text)
    while i < n and text[i] in WHITESPACE:
        i += 1
    return i


def _code_for_decode_error(exc: json.JSONDecodeError) -> str:
    '''把标准库的 JSONDecodeError 映射成稳定 code（只做分类，不重复解析）。'''
    message = exc.msg
    if message.startswith('Unterminated string'):
        return 'UNTERMINATED_STRING'
    if 'escape' in message:
        return 'INVALID_ESCAPE'
    if 'control character' in message:
        return 'CONTROL_CHAR_IN_STRING'
    if 'property name' in message:
        return 'INVALID_OBJECT'
    if message.startswith("Expecting ':'"):
        return 'MISSING_COLON'
    if message.startswith("Expecting ','"):
        return 'MISSING_COMMA'
    if message.startswith("Expecting value"):
        return 'INVALID_VALUE'
    if message.startswith('Extra data'):
        return 'TRAILING_DATA'
    return 'INVALID_VALUE'


def _decode_error(exc: json.JSONDecodeError) -> JsonSpanError:
    return JsonSpanError(_code_for_decode_error(exc), exc.msg, exc.pos)


def _scan_key(text: str, i: int) -> tuple[str, int]:
    '''从开引号位置 i 扫出键：scanstring 负责转义/\\uXXXX/未闭合/控制字符的校验。'''
    try:
        # scanstring(s, end) 的 end 是开引号之后的位置；返回闭引号之后的下标。
        return json.decoder.scanstring(text, i + 1, True)
    except json.JSONDecodeError as exc:
        raise _decode_error(exc) from exc


def _scan_value(text: str, i: int) -> tuple[Any, int]:
    '''从值起点 i 用 raw_decode 解析出一个值，返回 (value, 值结束位置)。'''
    try:
        value, end = _DECODER.raw_decode(text, i)
    except _NonStandardConstant as exc:
        raise JsonSpanError('INVALID_LITERAL', '非标准 JSON 字面量', i) from exc
    except json.JSONDecodeError as exc:
        raise _decode_error(exc) from exc
    except RecursionError as exc:
        raise JsonSpanError('NESTING_TOO_DEEP', 'JSON 嵌套过深', i) from exc
    return value, end


def _check_value_boundary(text: str, end: int, value: Any) -> None:
    '''raw_decode 之后的边界校验：值后面不能紧跟非法字符。

    标准库对数字/字面量是宽松的（1e、1-2、01、1.、truex 都会先解出前缀值），
    所以「值结束位置之后第一个字符 ∈ 空白 , } ]」或已到文本末尾，才说明这个值
    在原文本里是完整的 token。
    '''
    if end >= len(text) or text[end] in VALUE_FOLLOWERS:
        return
    if isinstance(value, bool) or value is None:
        _fail('INVALID_LITERAL', '字面量后出现非法字符', end)
    if isinstance(value, (int, float)):
        _fail('INVALID_NUMBER', '数字后出现非法字符', end)
    _fail('INVALID_VALUE', 'JSON 值后出现非法字符', end)


def top_level_spans(text: str) -> dict[str, tuple[int, int]]:
    '''返回顶层对象每个键的值在 text 中的 [start, end) 字符区间。

    值区间的首尾都不含周围的空白；text[start:end] 就是该值原始文本。
    非对象根、重复键、尾随数据、任何畸形 JSON 都抛 JsonSpanError。

    实现：根层按「键字符串 → 冒号 → 值」逐对推进，键用 scanstring 扫，值用 raw_decode
    定位结束位置；嵌套对象/数组/字符串里的括号与转义全部由标准库消费，因此区间边界
    只由根层的 `,` / `}` 决定，不会被章节值内部的结构误判。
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
    i = _skip_ws(text, i + 1)
    if i < n and text[i] == '}':
        i += 1
    else:
        while True:
            if i >= n or text[i] != '"':
                _fail('INVALID_OBJECT', '对象键必须是字符串', i)
            key_start = i
            key, i = _scan_key(text, i)
            i = _skip_ws(text, i)
            if i >= n or text[i] != ':':
                _fail('MISSING_COLON', '对象键后缺少冒号', i)
            i = _skip_ws(text, i + 1)
            value_start = i
            value, i = _scan_value(text, i)
            _check_value_boundary(text, i, value)
            if key in spans:
                _fail('DUPLICATE_KEY', '顶层键重复', key_start)
            spans[key] = (value_start, i)
            i = _skip_ws(text, i)
            if i >= n:
                _fail('UNTERMINATED_OBJECT', '对象没有闭括号', i)
            if text[i] == ',':
                i = _skip_ws(text, i + 1)
                if i < n and text[i] == '}':
                    _fail('TRAILING_COMMA', '对象尾随逗号', i)
                continue
            if text[i] == '}':
                i += 1
                break
            _fail('MISSING_COMMA', '对象成员之间缺少逗号', i)
    i = _skip_ws(text, i)
    if i != n:
        _fail('TRAILING_DATA', 'JSON 对象后还有多余字符', i)
    return spans

def slice_value(text: str, section: str) -> str:
    spans = top_level_spans(text)
    span = spans.get(section)
    if span is None:
        _fail('SECTION_NOT_FOUND', '顶层没有该章节键：' + section, 0)
    start, end = span
    if start < 0 or end < start or end > len(text):
        _fail('INVALID_SPAN', '扫描器返回越界区间', start)
    return text[start:end]


def _splice_raw(text: str, start: int, stop: int, replacement: str) -> str:
    '''内部原语：在已知 [start, stop) 区间内替换值文本，只保留 span 外部的前导/尾随空白。

    外部只能走 apply_section：它先 format_value_like_span 再调用这里，
    缩进由 apply_section 统一负责；直接调用本函数会跳过格式化。
    业务链路的唯一入口是 app/ops/splice.py::splice_raw_text（apply_section + 三道自检）。
    '''
    original = text[start:stop]
    lead = original[:len(original) - len(original.lstrip(WHITESPACE))]
    trail = original[len(original.rstrip(WHITESPACE)):]
    core = original[len(lead):len(original) - len(trail)] if trail else original[len(lead):]
    # 值没有变化时直接返回原文，保证「用原切片原位替换」是逐字节恒等。
    if replacement == original or replacement == core:
        return text
    return text[:start] + lead + replacement + trail + text[stop:]


def _splice_text(text: str, section: str, replacement: str, spans: dict[str, tuple[int, int]] | None = None) -> str:
    '''内部原语：只替换顶层 section 的**已格式化值文本**，其余字节原样保留。

    这是给测试和取证脚本验证原始替换语义的入口；业务代码必须走 splice.splice_raw_text。
    spans 可由调用方传入，避免已经扫描过时重复扫描；缺省时现场调用 top_level_spans。
    '''
    spans = spans if spans is not None else top_level_spans(text)
    span = spans.get(section)
    if span is None:
        _fail('SECTION_NOT_FOUND', '顶层没有该章节键：' + section, 0)
    # 模型输出可能自带首尾换行/空格；拼接只使用值本身，外部空白一律取原文。
    replacement = replacement.strip('\n\t ')
    try:
        json.loads(replacement)
    except json.JSONDecodeError as exc:
        _fail('INVALID_REPLACEMENT', '替换值不是单个 JSON 值', exc.pos)
    start, stop = span
    result = _splice_raw(text, start, stop, replacement)
    try:
        json.loads(result)
    except json.JSONDecodeError as exc:
        _fail('INVALID_RESULT', '替换后的文档不是合法 JSON', exc.pos)
    return result


def _line_indent(text: str, start: int) -> str:
    '''取值所在行的行首缩进（只含空格/制表符）。'''
    line_start = text.rfind('\n', 0, start) + 1
    prefix = text[line_start:start]
    return prefix[:len(prefix) - len(prefix.lstrip(WHITESPACE))]


def _ensure_ascii_like_span(core: str) -> bool:
    '''推断原 span 的非 ASCII 写法，决定 json.dumps 的 ensure_ascii。

    规则：
    - 只有真正的 \\uXXXX 转义、没有字面非 ASCII：True（复现转义写法）；
    - 只有字面非 ASCII、没有转义：False（复现原字符）；
    - 两者混合：单个 ensure_ascii 开关无法同时复现，保守回退 False（服务默认写法），
      不抛异常，保证替换后的文档仍是合法 JSON。
    '''
    has_escape = bool(UNICODE_ESCAPE_RE.search(core))
    has_literal = any(ord(ch) > 127 for ch in core)
    if has_escape and has_literal:
        return False
    return has_escape


def format_value_like_span(text: str, start: int, stop: int, value: Any) -> str:
    '''按原文档的缩进风格序列化新值，只返回值本身。

    span 外部的前导/尾随空白由 _splice_raw 保留；这里不继承原值内部的
    任何空白。indent=2 等美化 JSON：用原值首个换行后的缩进减去行首缩进，得到每级
    缩进宽度；序列化后给后续每一行补上行首缩进，使替换后的整份文档仍与
    strict_dumps(obj, indent=2) 的对应结果逐字符一致。
    序列化统一走 strict_dumps：模型给出的值里含 inf/nan 时直接 502，不会写出 Infinity。
    '''
    original = text[start:stop]
    core = original.strip(WHITESPACE)
    if '\n' not in core:
        return dumps_compact(value)
    base = _line_indent(text, start)
    match = re.search(r'\n([ \t]+)', core)
    width = 2
    if match:
        first = match.group(1)
        width = len(first) - len(base) if first.startswith(base) else len(first)
        width = max(1, width)
    ensure_ascii = _ensure_ascii_like_span(core)
    # sort_keys：新值按规范化序列化的键序写出，拼回后整份文档仍是 canonical 文本。
    # strict_dumps（allow_nan=False）：非有限数值在这里就 502，绝不写进拼接结果。
    lines = strict_dumps(value, ensure_ascii=ensure_ascii, indent=width, sort_keys=True).splitlines()
    # dumps 的续行只带相对缩进；这里统一补文档级 base，且只检查首条续行，
    # 防止调用方把已经带绝对缩进的行再次前缀（更深层嵌套由 dumps 自身保证）。
    if base and len(lines) > 1:
        assert not lines[1].startswith(base + ' ' * width), 'double indent in formatted value'
    formatted = '\n'.join([lines[0]] + [base + line for line in lines[1:]])
    return formatted


def apply_section(json_text: str, section: str, value: Any) -> str:
    '''唯一公开的章节替换入口：扫描区间 → 按原文档风格格式化 → 原位拼接。

    外部只能走 apply_section，缩进由它统一负责；它不会暴露可跳过格式化的入口。
    返回值保证仍是合法 JSON，失败统一抛 JsonSpanError。
    '''
    spans = top_level_spans(json_text)
    span = spans.get(section)
    if span is None:
        _fail('SECTION_NOT_FOUND', '顶层没有该章节键：' + section, 0)
    start, stop = span
    formatted = format_value_like_span(json_text, start, stop, value)
    result = _splice_raw(json_text, start, stop, formatted)
    try:
        json.loads(result)
    except json.JSONDecodeError as exc:
        _fail('INVALID_RESULT', '替换后的文档不是合法 JSON', exc.pos)
    return result


def dumps_compact(value: Any) -> str:
    '''紧凑值序列化：同样走 strict_dumps，非有限数值 502 而不是写出 Infinity。'''
    return strict_dumps(value, separators=(',', ':'), sort_keys=True)


def splice_raw_bytes(raw: bytes, section: str, section_value: Any) -> bytes:
    '''字节级保形分节替换：未替换章节保持原字节，目标 span 只替换中间值文本。

    span 的前导/尾随空白原样保留；美化 JSON 的目标值按原缩进宽度重新序列化，
    因此 indent=2 文档替换后仍与 json.dumps(新对象, indent=2) 逐字节一致。
    '''
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise JsonSpanError('INVALID_UTF8', '输入不是合法 UTF-8', exc.start) from exc
    return apply_section(text, section, section_value).encode('utf-8')
