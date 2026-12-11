#!/usr/bin/env python
# -*- coding: utf-8 -*-
'''正文实体自检：统计 Markdown 正文里六种 HTML 实体的命中数。'''
from __future__ import annotations

import sys
from pathlib import Path

ENTITIES = ('&quot;', '&#x27;', '&gt;', '&lt;', '&amp;', '&#39;')


def count_entities(text: str) -> dict[str, int]:
    '''返回每种实体在正文里的命中数；互不重叠，直接 str.count。'''
    return {entity: text.count(entity) for entity in ENTITIES}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print('USAGE: python scripts/check_body.py <正文文件>', file=sys.stderr)
        return 2
    path = Path(argv[1])
    if not path.is_file():
        print(f'RESULT: FAIL reason=file_not_found path={path}', file=sys.stderr)
        return 2
    text = path.read_text(encoding='utf-8')
    hits = count_entities(text)
    for entity, count in hits.items():
        print(f'{entity}\t{count}')
    total = sum(hits.values())
    print(f'ENTITIES={total}')
    return 0 if total == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))