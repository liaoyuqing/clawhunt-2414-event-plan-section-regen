'''PostgreSQL 16 生产栈实跑取证：建独立库 → alembic upgrade head → 全套 pytest。

连接信息全部来自环境变量（PG16_HOST/PG16_PORT/PG16_PASSWORD/PG16_ADMIN_DB），
仓库与日志里都不出现真实地址、库名与口令；日志只打印脱敏后的 URL。
用法：设置上述环境变量后 python scripts/pg16_run.py --db <独立库名>
'''
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
for _stream in (sys.stdout, sys.stderr):
    # 控制台默认可能是 GBK：显式切成 UTF-8，避免中文日志打印时抛 UnicodeEncodeError。
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8', errors='replace')


def _env(name: str) -> str:
    value = os.environ.get(name, '').strip()
    if not value:
        raise SystemExit('RESULT: FAIL reason=missing_env_' + name)
    return value


def build_url(db: str) -> str:
    '''拼 SQLAlchemy URL：口令 percent-encoding 后再拼，绝不落盘。'''
    password = quote(_env('PG16_PASSWORD'), safe='')
    return (
        'postgresql+psycopg://postgres:' + password
        + '@' + _env('PG16_HOST') + ':' + _env('PG16_PORT') + '/' + db
    )


def redact(url: str) -> str:
    '''日志只留 scheme 与库名，口令整段替换。'''
    head, _, tail = url.partition('@')
    scheme = head.partition('://')[0]
    db = tail.rpartition('/')[2]
    return scheme + '://postgres:<redacted>@<host>/' + db


# 子进程（pytest/alembic）自己的告警会带解释器安装路径（盘符开头的绝对路径，
# 典型是 site-packages 下的 pytest 插件文件）。证据日志要进公开仓库，
# 这类本机绝对路径一律按 <local>/<basename> 折叠，只保留文件名与行号。
# 盘符字符前必须是行首或非字母数字：否则 psycopg 的 URL scheme 会被误当成盘符路径。
_WIN_ABS_PATH = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?:[^\\/\s:*?"<>|]+[\\/])*[^\\/\s:*?"<>|]*')
_POSIX_HOME_PATH = re.compile(r'/(?:home|root|Users)/[^\s:*?"<>|]+')


def scrub(text: str) -> str:
    '''把本机绝对路径折叠成 <local>/<basename>，保留行号后缀（...plugin.py:306）。'''
    def _fold(match: re.Match) -> str:
        raw = match.group(0)
        name = re.split(r'[\\/]', raw.rstrip('\\/'))[-1]
        return '<local>/' + name if name else '<local>'

    return _POSIX_HOME_PATH.sub(_fold, _WIN_ABS_PATH.sub(_fold, text))


def admin(sql: str) -> list:
    '''在管理库上执行建库/删库语句。'''
    import psycopg

    dsn = {
        'host': _env('PG16_HOST'), 'port': int(_env('PG16_PORT')), 'user': 'postgres',
        'password': _env('PG16_PASSWORD'), 'dbname': _env('PG16_ADMIN_DB'), 'connect_timeout': 10,
    }
    conn = psycopg.connect(**dsn, autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        return [row[0] for row in cur.fetchall()] if cur.description else []
    finally:
        conn.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', required=True, help='本单专用独立库名，每次重建')
    parser.add_argument('--out', default='evidence')
    parser.add_argument('--skip-create', action='store_true')
    args = parser.parse_args(argv[1:])
    outdir = ROOT / args.out
    outdir.mkdir(parents=True, exist_ok=True)

    print('[1/4] read server version')
    server = admin('select version()')[0].split(' on ')[0]
    print('PG16_SERVER: ' + server)
    if not server.startswith('PostgreSQL 16'):
        print('RESULT: FAIL reason=not_pg16')
        return 1

    if not args.skip_create:
        print('[2/4] recreate dedicated database')
        admin('drop database if exists "' + args.db + '" with (force)')
        admin('create database "' + args.db + '"')
        rows = admin("select datname from pg_database where datname = '" + args.db + "'")
        print('CREATED_DB: ' + (rows[0] if rows else 'MISSING'))
    else:
        print('[2/4] reuse existing database')

    url = build_url(args.db)
    # PYTHONIOENCODING：子进程（alembic/pytest）按 UTF-8 输出，证据日志里不会出现乱码。
    env = dict(os.environ, DATABASE_URL=url, PYTHONIOENCODING='utf-8')
    print('DB_URL: ' + redact(url))

    print('[3/4] alembic upgrade head')
    alembic = subprocess.run(
        [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
        check=False, cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding='utf-8', errors='replace',
    )
    alog = scrub(alembic.stdout + alembic.stderr)
    print(alog.rstrip())
    print('ALEMBIC_EXIT: ' + str(alembic.returncode))
    (outdir / 'pg16-alembic.log').write_text(
        'PG16_SERVER: ' + server + '\nDB_URL: ' + redact(url) + '\n'
        + alog + '\nALEMBIC_EXIT: ' + str(alembic.returncode) + '\n',
        encoding='utf-8',
    )
    if alembic.returncode != 0:
        print('RESULT: FAIL reason=alembic')
        return alembic.returncode

    print('[4/4] pytest on PostgreSQL 16')
    pytest = subprocess.run(
        [sys.executable, '-m', 'pytest', '-o', 'addopts=', '-q'],
        check=False, cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding='utf-8', errors='replace',
    )
    plog = scrub(pytest.stdout + pytest.stderr)
    print(plog.rstrip()[-4000:])
    print('PYTEST_EXIT: ' + str(pytest.returncode))
    (outdir / 'pg16-pytest.log').write_text(
        'PG16_SERVER: ' + server + '\nDB_URL: ' + redact(url) + '\n'
        + 'DIALECT: postgresql+psycopg (psycopg 3)\n'
        + plog + '\nPYTEST_EXIT: ' + str(pytest.returncode) + '\n',
        encoding='utf-8',
    )
    print('RESULT: ' + ('OK' if pytest.returncode == 0 else 'FAIL'))
    return pytest.returncode


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
