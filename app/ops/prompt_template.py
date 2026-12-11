'''提示词模板加载与渲染。

模板是仓库里的真实文件（prompts/ops/event_plan_section/v1.md），front-matter 声明
feature_code / schema_id / version / variables；正文用 {{var}} 占位。
load_template 会校验「正文里出现的变量都在 variables 里声明」，避免拼错槽位。
'''
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VAR_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')


class PromptValueRejected(ValueError):
    '''插入值仍可能闭合数据区/伪造占位符；渲染层直接拒绝，接口映射为 500。'''


# 插入值边界：先按 JSON 语法序列化，再只对字符串内容套固定顺序的 unicode 转义表。
# 表中的 \uXXXX 是 JSON 标准转义，json.loads('"\u003e"') 解码后严格等于 '>'，
# 因此语义不变、字节可逆；但渲染出的提示词文本里不再出现可被模型当成
# 标签边界的 < / >，也不再出现可被当成模板占位符的 { / }。
# 顺序固定为 & < > { } U+2028 U+2029；先做 json.dumps 再替换，表只作用于
# 字符串内容，不触碰 JSON 外层结构。U+2028/U+2029 是 JS/JSON 行分隔符，
# 也必须转义，避免日志/前端按行截断。
_JSON_ESCAPES = (
    ('&', '\\u0026'),
    ('<', '\\u003c'),
    ('>', '\\u003e'),
    ('{', '\\u007b'),
    ('}', '\\u007d'),
    ('\u2028', '\\u2028'),
    ('\u2029', '\\u2029'),
)
_TEXT_ESCAPES = (('&', '\\u0026'), ('<', '\\u003c'), ('>', '\\u003e'))


def _escape(value: str, table: tuple[tuple[str, str], ...]) -> str:
    for char, replacement in table:
        value = value.replace(char, replacement)
    return value


def _neutralize(value: Any, *, json_text: bool = False) -> str:
    '''把插入值变成不可能闭合数据区的文本。

    - 普通字符串：json.dumps 成带引号的 JSON 字符串字面量，再套完整转义表；
    - 已序列化的 JSON 文本（json_text=True）：只转义 & < >，保持 JSON 结构不变；
    - dict/list：json.dumps 后只转义 & < >，结构括号保留。
    '''
    if json_text and isinstance(value, str):
        encoded = _escape(value, _TEXT_ESCAPES)
    else:
        encoded = json.dumps(value, ensure_ascii=True)
        table = _JSON_ESCAPES if isinstance(value, str) else _TEXT_ESCAPES
        encoded = _escape(encoded, table)
    unsafe = '</' in encoded
    # 结构 JSON 的 {{ / }} 是正常嵌套；只有作为数据字符串插入的值才要求连它们也不出现。
    if not json_text:
        unsafe = unsafe or '{{' in encoded
    if isinstance(value, str) and not json_text:
        unsafe = unsafe or '}}' in encoded
    if unsafe:
        raise PromptValueRejected('插入值仍包含可闭合数据区的字面串')
    return encoded


def compile_tokens(body: str) -> tuple[tuple[str, str], ...]:
    '''加载时一次性切分模板：literal 与 var 交替，渲染时只查表拼接。'''
    pieces = VAR_RE.split(body)
    tokens: list[tuple[str, str]] = []
    for index, piece in enumerate(pieces):
        tokens.append(('var', piece) if index % 2 else ('text', piece))
    return tuple(tokens)


@dataclass(frozen=True)
class PromptTemplate:
    path: Path
    feature_code: str
    schema_id: str
    version: str
    variables: tuple[str, ...]
    body: str
    tokens: tuple[tuple[str, str], ...]

    def render(self, values: dict[str, Any]) -> str:
        missing = [v for v in self.variables if v not in values]
        if missing:
            raise KeyError('模板缺少变量: ' + ', '.join(sorted(missing)))
        # 渲染只遍历加载时编译好的 token；插入值不再进入正则扫描。
        # instruction 必须已由 _neutralize 处理：这里再做一次边界断言，
        # 任何能闭合数据区或伪造占位符的值都直接拒绝，不拼接。
        parts: list[str] = []
        for kind, value in self.tokens:
            if kind == 'text':
                parts.append(value)
                continue
            rendered = str(values[value])
            if value == 'instruction' and ('</' in rendered or '{{' in rendered or '}}' in rendered):
                raise PromptValueRejected('instruction 含未转义的闭合/占位符字面串')
            parts.append(rendered)
        return ''.join(parts)


def _parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith('---'):
        return {}, text
    parts = text.split('---', 2)
    if len(parts) < 3:
        return {}, text
    meta_text = parts[1]
    body = parts[2].lstrip('\n')
    meta: dict[str, Any] = {}
    current_vars: list[str] | None = None
    for raw in meta_text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith('#'):
            continue
        if line.startswith('  - ') and current_vars is not None:
            current_vars.append(line[4:].strip().strip('\"'))
            continue
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        key = key.strip()
        value = value.strip()
        if key == 'variables':
            current_vars = []
            meta[key] = current_vars
            continue
        current_vars = None
        meta[key] = value.strip('\"')
    return meta, body


def load_template(path: Path | str) -> PromptTemplate:
    target = Path(path)
    with open(target, 'r', encoding='utf-8') as fh:
        text = fh.read()
    meta, body = _parse_front_matter(text)
    variables = tuple(meta.get('variables') or ())
    used = set(VAR_RE.findall(body))
    undeclared = sorted(used - set(variables))
    if undeclared:
        raise ValueError(str(target) + ' 出现未声明变量: ' + ', '.join(undeclared))
    return PromptTemplate(
        path=target,
        feature_code=str(meta.get('feature_code', '')),
        schema_id=str(meta.get('schema_id', '')),
        version=str(meta.get('version', 'v1')),
        variables=variables,
        body=body,
        tokens=compile_tokens(body),
    )


def undeclared_variables(path: Path | str) -> list[str]:
    target = Path(path)
    with open(target, 'r', encoding='utf-8') as fh:
        text = fh.read()
    meta, body = _parse_front_matter(text)
    declared = set(meta.get('variables') or ())
    return sorted(set(VAR_RE.findall(body)) - declared)
