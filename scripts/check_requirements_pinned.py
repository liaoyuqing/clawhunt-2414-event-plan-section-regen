'''依赖锁定自检：requirements.txt 每一行都必须是 name==x.y.z（纯标准库，无三方依赖）。

用法：python scripts/check_requirements_pinned.py
判据：出现 >= / > / ~= / ^ / 裸包名 即失败；全部通过打印 RESULT: PASS packages=<n>。
'''
from __future__ import annotations

import re
import sys
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / 'requirements.txt'
# name（可带 extras）== x.y.z（可带本地版本后缀），不允许范围运算符。
PINNED = re.compile(
    r'^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*$'
)
RANGE_OPERATORS = ('>=', '<=', '~=', '!=', '===', '^')


def main() -> int:
    text = REQUIREMENTS.read_text(encoding='utf-8')
    packages = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        for operator in RANGE_OPERATORS:
            if operator in line:
                print('[FAIL] 依赖使用范围运算符：' + line)
                return 1
        if '>' in line or '<' in line:
            print('[FAIL] 依赖未锁定：' + line)
            return 1
        if not PINNED.match(line):
            print('[FAIL] 不是 name==x.y.z 形式：' + line)
            return 1
        packages += 1
    if packages == 0:
        print('[FAIL] requirements.txt 没有可校验的依赖行')
        return 1
    print('RESULT: PASS packages=' + str(packages))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
