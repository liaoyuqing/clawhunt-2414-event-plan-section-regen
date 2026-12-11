# 模型输出按 event_plan 对应子 Schema 校验。
#
# 子 Schema 就是该章节自身的取值 Schema（例如 agenda 是数组 Schema，
# items 通过本地 $defs 引用 agenda_item），所以校验时直接校验章节值。
# 错误条目同时给出两种定位信息：
# - path：实例 JSON Pointer（如 /0/start）
# - items_path：带 items 关键字段的定位（如 /items/0/start），便于按字段定位。
from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator


def _pointer(path: Any) -> str:
    parts = [str(p) for p in path]
    return '/' + '/'.join(parts) if parts else '/'


def _is_array_schema(sub_schema: dict[str, Any]) -> bool:
    kind = sub_schema.get('type')
    return kind == 'array' or (isinstance(kind, list) and 'array' in kind)


def validate_section(sub_schema: dict[str, Any], value: Any) -> list[dict[str, Any]]:
    # 返回错误列表；空列表表示通过。
    #
    # value 是模型给出的该章节的值（不是包着章节键的对象）。
    # 错误项字段：path（实例 JSON Pointer）、items_path、message、validator。
    errors: list[dict[str, Any]] = []
    validator = Draft202012Validator(sub_schema)
    array_like = _is_array_schema(sub_schema)
    for err in validator.iter_errors(value):
        instance_path = _pointer(err.absolute_path)
        items_path = ('/items' + instance_path) if (array_like and instance_path != '/') else instance_path
        errors.append(
            {
                'path': instance_path,
                'items_path': items_path,
                'message': err.message,
                'validator': str(err.validator),
            }
        )
    errors.sort(key=lambda e: e['path'])
    return errors
