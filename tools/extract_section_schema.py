# 子 Schema 抽取工具：把 event_plan 主 Schema 里某个章节的 Schema 抽成自包含 JSON。
#
# 用法：
#   python tools/extract_section_schema.py agenda
#   python tools/extract_section_schema.py risks
#
# 输出：该章节完整的子 Schema（sort_keys + indent=2，$ref 全部就地展开，无残留引用），
# 末行一行机读结果：RESULT: OK section=<name> type=<object|array> required=<n>；
# 未知章节打印 RESULT: FAIL section=<name> reason=unknown_section 并以退出码 2 结束。
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK：统一改成 UTF-8，避免管道读取方解码失败。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from app.ops.event_plan_schema import (  # noqa: E402
    SECTIONS,
    extract_subschema,
    load_event_plan_schema,
)


def _deref(node: Any, defs: dict[str, Any], seen: tuple[str, ...] = ()) -> Any:
    '''就地展开 #/$defs/<name> 引用，得到不含 $ref 的自包含节点。'''
    if isinstance(node, dict):
        ref = node.get('$ref')
        if isinstance(ref, str) and ref.startswith('#/$defs/'):
            name = ref[len('#/$defs/'):]
            if name in seen or name not in defs:
                raise KeyError('无法展开的引用：' + name)
            return _deref(defs[name], defs, seen + (name,))
        return {key: _deref(value, defs, seen) for key, value in node.items() if key != '$defs'}
    if isinstance(node, list):
        return [_deref(item, defs, seen) for item in node]
    return node


def extract(section: str) -> dict[str, Any]:
    '''抽取某章节的子 Schema，返回自包含（无 $ref）的 JSON Schema 对象。'''
    if section not in SECTIONS:
        raise KeyError(section)
    sub = extract_subschema(load_event_plan_schema(), section)
    return _deref(sub, sub.get('$defs') or {})


def describe(section: str, sub: dict[str, Any]) -> str:
    node = sub.get('items') if sub.get('type') == 'array' else sub
    required = node.get('required') if isinstance(node, dict) else None
    return ('RESULT: OK section=' + section + ' type=' + str(sub.get('type'))
            + ' required=' + str(len(required or [])))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    section = args[0] if args else ''
    try:
        sub = extract(section)
    except KeyError:
        print('RESULT: FAIL section=' + section + ' reason=unknown_section')
        return 2
    print(json.dumps(sub, ensure_ascii=False, indent=2, sort_keys=True))
    print(describe(section, sub))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
