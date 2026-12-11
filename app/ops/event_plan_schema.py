'''event_plan 主 Schema 加载与子 Schema 抽取工具。

抽取规则：把主 Schema 的 properties[section] 连同它内部引用到的 $defs 一并带出，
得到一份可独立通过 Draft202012Validator.check_schema 的子 Schema；
并且保证子 Schema 的 properties 只含该章节自己的键，不会把别的章节漏进来。
'''
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from app.core.config import PROJECT_ROOT

DEFAULT_SCHEMA_PATH = PROJECT_ROOT / 'schemas' / 'ops' / 'event_plan.v1.json'

SECTIONS: tuple[str, ...] = ('agenda', 'roles', 'materials', 'promotion_plan', 'risks')
# 子 Schema 的文档 id 用仓库内相对名，不引入外部链接；
# SCHEMA_DIALECT 只是 JSON Schema 规范的标准标识。
SOURCE_SCHEMA_ID = 'ops/event_plan.v1.json'
SCHEMA_DIALECT = 'https://json-schema.org/draft/2020-12/schema'
SECTION_LABELS: dict[str, str] = {
    'agenda': '议程',
    'roles': '分工',
    'materials': '物料清单',
    'promotion_plan': '宣传节奏',
    'risks': '风险预案',
}


def load_event_plan_schema(path: Path | str | None = None) -> dict[str, Any]:
    # 默认 Schema 路径跟着代码走，不依赖任何配置或环境变量。
    target = Path(path) if path else DEFAULT_SCHEMA_PATH
    with open(target, 'r', encoding='utf-8') as fh:
        return json.load(fh)


@lru_cache(maxsize=8)
def _cached_schema(path_str: str, mtime: float) -> dict[str, Any]:
    with open(path_str, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def get_event_plan_schema(path: Path | str | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_SCHEMA_PATH
    return _cached_schema(str(target), target.stat().st_mtime)


def _collect_refs(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get('$ref')
        if isinstance(ref, str) and ref.startswith('#/$defs/'):
            found.add(ref[len('#/$defs/'):])
        for value in node.values():
            _collect_refs(value, found)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, found)


def extract_subschema(event_plan_schema: dict[str, Any], section: str) -> dict[str, Any]:
    '''从 event_plan 主 Schema 抽出某个 section 的子 Schema（可独立校验）。

    - properties 只含该 section 自己的键（items 走 $defs 引用，不带其它章节）；
    - 内部 $ref 指向的 $defs 一并带出并改写为本地 $defs；
    - 结果必须能通过 Draft202012Validator.check_schema。
    '''
    if section not in SECTIONS:
        raise KeyError(section)
    props = event_plan_schema.get('properties') or {}
    if section not in props:
        raise KeyError(section)
    node = json.loads(json.dumps(props[section]))
    defs = event_plan_schema.get('$defs') or {}
    used: set[str] = set()
    _collect_refs(node, used)
    kept_defs = {name: defs[name] for name in sorted(used) if name in defs}
    base_id = str(event_plan_schema.get('$id') or SOURCE_SCHEMA_ID)
    # $id 不能带非空片段（JSON Schema 元 Schema 要求 ^[^#]*#?$），
    # 因此子 Schema 用独立文档 id，内部的 $ref 仍指向本地 $defs。
    stem = base_id.split('#')[0].rsplit('.', 1)[0]
    sub: dict[str, Any] = {
        '$schema': event_plan_schema.get('$schema') or SCHEMA_DIALECT,
        '$id': stem + '.' + section + '.json',
        'title': 'ops.event_plan 子 Schema：' + SECTION_LABELS.get(section, section),
    }
    sub.update(node)
    if kept_defs:
        sub['$defs'] = kept_defs
    Draft202012Validator.check_schema(sub)
    return sub


def subschema_for(section: str, path: Path | str | None = None) -> dict[str, Any]:
    return extract_subschema(get_event_plan_schema(path), section)


def sub_schema_properties(section: str, path: Path | str | None = None) -> set[str]:
    # 返回该章节的字段名清单：数组型章节解析 items 的 $ref，
    # 对象型章节直接取 properties。
    sub = subschema_for(section, path)
    items = sub.get('items')
    if isinstance(items, dict) and isinstance(items.get('$ref'), str):
        ref_name = items['$ref'].rsplit('/', 1)[-1]
        defs = sub.get('$defs') or {}
        return set(((defs.get(ref_name) or {}).get('properties') or {}).keys())
    return set((sub.get('properties') or {}).keys())
