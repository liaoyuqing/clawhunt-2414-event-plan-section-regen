# 演示用：把 operators 表 seed 到指定数据库。
# 用法：python tools/seed_operators.py            # 用进程环境里的 DATABASE_URL
#       python tools/seed_operators.py --env-file .env.local
#       DATABASE_URL=sqlite:///./data/app.db python tools/seed_operators.py
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, 'reconfigure'):
        _s.reconfigure(encoding='utf-8')

from app.core.db import get_engine, get_sessionmaker  # noqa: E402
from app.models import Base  # noqa: E402
from app.seed import DEMO_OPERATORS, seed_operators  # noqa: E402


def load_env_file(path: str) -> None:
    '''把 KEY=VALUE 行读入 os.environ；已存在的变量不覆盖，不打印值。'''
    file_path = Path(path)
    if not file_path.exists():
        raise SystemExit('env file not found: ' + str(file_path))
    for raw in file_path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[len('export '):].lstrip()
        if '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        os.environ.setdefault(key, value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--env-file', help='读取 KEY=VALUE 的本地环境文件')
    args = parser.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    engine = get_engine()
    Base.metadata.create_all(engine)
    session = get_sessionmaker()()
    try:
        created = seed_operators(session)
    finally:
        session.close()
    print('seeded=' + (','.join(created) if created else '(already present)'))
    for row in DEMO_OPERATORS:
        print('operator=' + row['operator_id'] + ' active=' + str(row['active']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
