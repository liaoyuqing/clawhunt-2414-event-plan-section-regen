# 子 Schema 抽取工具（CLI）
# 从 schemas/ops/event_plan.v1.json 抽出各 section 的子 Schema，输出可独立校验的 JSON Schema。
#
# 用法：
#   python tools/extract_subschema.py --list
#   python tools/extract_subschema.py agenda
#   python tools/extract_subschema.py --all --out schemas/ops/event_plan_subschemas
#
# 说明：抽取时保留子 Schema 内部的 $ref，并把引用到的 $defs 一并带出（改写为本地 $defs），
# 因此输出的子 Schema 可以直接用 Draft202012Validator 独立校验该章节。
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 输出统一 UTF-8：Windows 控制台默认 GBK，若不管编码，管道读取方（测试、CI）
# 用 utf-8 解码时就会撞 UnicodeDecodeError。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from app.ops.event_plan_schema import (  # noqa: E402
    SECTIONS,
    SECTION_LABELS,
    extract_subschema,
    load_event_plan_schema,
    sub_schema_properties,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='抽取 event_plan 子 Schema')
    parser.add_argument('section', nargs='?', help='章节键：' + ' / '.join(SECTIONS))
    parser.add_argument('--list', action='store_true', help='列出全部章节')
    parser.add_argument('--all', action='store_true', help='导出全部章节')
    parser.add_argument('--out', default=None, help='--all 时的输出目录')
    parser.add_argument('--schema', default=None, help='主 Schema 路径（默认取配置路径）')
    args = parser.parse_args(argv)

    schema = load_event_plan_schema(args.schema)

    if args.list or (not args.section and not args.all):
        for key in SECTIONS:
            print(key + '\t' + SECTION_LABELS[key] + '\t' + ','.join(sorted(sub_schema_properties(key, args.schema))))
        return 0

    if args.all:
        out_dir = Path(args.out) if args.out else ROOT / 'schemas' / 'ops' / 'event_plan_subschemas'
        out_dir.mkdir(parents=True, exist_ok=True)
        for key in SECTIONS:
            sub = extract_subschema(schema, key)
            target = out_dir / (key + '.json')
            with open(target, 'w', encoding='utf-8') as fh:
                json.dump(sub, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.write('\n')
            print('wrote ' + str(target))
        return 0

    sub = extract_subschema(schema, args.section)
    print(json.dumps(sub, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
