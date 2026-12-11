'''运营指令的结构化封装：指令是 JSON 数据字段，不参与模板正文拼接。

长度按 Unicode 码点计算：>200 直接拒绝（不截断），空串也拒绝；
清洗保留换行（0x0A）与制表（0x09），其余 C0/C1 控制字符替换为一个空格，
再把连续两个以上的空格/制表折叠成一个空格；换行是数据换行，不是分隔符
（模型侧用 USER_INSTRUCTION_BEGIN/END 界定数据区），因此不能被折叠掉。
控制字符替换而不是删除，避免前后两段文本粘连成一句。
同时剔除 USER_INSTRUCTION_BEGIN/END 分隔符字样，防止指令伪造数据区边界。
不删除 {{ }}、<| |> 等标记——它们进入 JSON 字符串后只是普通字符。
'''
from __future__ import annotations

import json
import re

MAX_INSTRUCTION_CHARS = 200

# C0/C1 控制字符 + 零宽/双向覆盖/词连接符（U+200B..U+200F, U+202A..U+202E, U+2060..U+2064, U+FEFF）；
# 只排除换行（0x0A）与制表（0x09）；回车（0x0D）也要替换成空格。
CONTROL_CHARS = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]')
SPACE_RUN = re.compile(r'[ \t]{2,}')
DELIMITER_RE = re.compile(r'USER_INSTRUCTION_(?:BEGIN|END)')


class InstructionError(ValueError):
    '''指令不满足边界；code 直接映射成接口的 422 error.code。'''

    def __init__(self, code: str, message: str, length: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.length = length


def sanitize_instruction(text: str, limit: int = MAX_INSTRUCTION_CHARS) -> str:
    '''校验码点长度、保留换行/制表、控制字符替换为空格并剔除边界字样；不截断。'''
    raw = text if isinstance(text, str) else ''
    if len(raw) > limit:
        raise InstructionError(
            'INSTRUCTION_TOO_LONG',
            'instruction 不能超过 ' + str(limit) + ' 字，当前 ' + str(len(raw)) + ' 字',
            len(raw),
        )
    spaced = CONTROL_CHARS.sub(' ', raw)
    spaced = SPACE_RUN.sub(' ', spaced)
    cleaned = DELIMITER_RE.sub('[instruction-marker]', spaced)
    if not cleaned.strip():
        raise InstructionError('INSTRUCTION_EMPTY', 'instruction 不能为空串', len(raw))
    return cleaned


def instruction_json(sanitized: str) -> str:
    '''把指令封装成独立 JSON 对象；json.dumps 会转义引号与反斜杠。'''
    return json.dumps({'user_instruction': sanitized}, ensure_ascii=False)
