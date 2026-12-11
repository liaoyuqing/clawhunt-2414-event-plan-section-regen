'''源码、文档与用例里不得再出现手写事务控制字面量（判词 2 的整改验收点之一）。

判据：全仓（.py/.md/.txt，跳过缓存与版本库目录）扫描该字面量，出现次数为 0。
事务类型改由连接参数声明（app/core/db.py 的 isolation_level），业务代码与用例都不再手写它。
'''
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUFFIXES = ('.py', '.md', '.txt')
# 拼出来构造关键字面量：本文件自身也不能出现它，否则扫描会命中自己。
NEEDLE = 'BEGIN' + ' ' + 'IMMEDIATE'
SKIP_DIRS = {'.git', '__pycache__', '.pytest_cache', '.ruff_cache', '.venv', 'node_modules'}


def _iter_files():
    for path in ROOT.rglob('*'):
        if not path.is_file() or path.suffix not in SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def test_handwritten_transaction_control_literal_is_absent():
    offenders: list[str] = []
    scanned = 0
    for path in _iter_files():
        scanned += 1
        text = path.read_text(encoding='utf-8', errors='replace')
        if NEEDLE in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == [], offenders
    print(f'SCAN files={scanned} handwritten_txn_control_absent=True')
