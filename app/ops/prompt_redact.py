'''提示词最小上下文：只有目标章节原文出网，其余字段的值一律替换成固定占位。

安全边界（预检整改）：分节重写只需要「目标章节原文 + 顶层键名骨架 + 子 Schema +
运营指令」。把整份草稿（title/goal 与另外 4 个章节）也塞进提示词，会让模型有机会在
输出里复述非目标章节的私有内容；这里在序列化之前就把所有非目标顶层键的值换成固定
占位串，模型只看得到键名，看不到值。

占位串是常量、不含任何原稿内容；tests/test_prompt_redaction.py 断言每个非目标键的
原文子串都不出现在渲染后的提示词里。
'''
from __future__ import annotations

from typing import Any

MASK = '[REDACTED_NON_TARGET_SECTION]'


def mask_non_target_fields(content: dict[str, Any], section: str) -> dict[str, Any]:
    '''返回新字典：只保留目标章节的值，其余顶层键的值统一替换为 MASK。

    不修改入参；键名与键序原样保留，模型仍能看到草稿的顶层结构骨架。
    目标章节不在草稿里时抛 KeyError（门禁阶段已保证五个章节齐全，这里是内部兜底）。
    '''
    if section not in content:
        raise KeyError('草稿缺少目标章节: ' + section)
    return {key: (value if key == section else MASK) for key, value in content.items()}
