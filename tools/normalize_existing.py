'''存量草稿原文一次性规范化：非 canonical 的重写并打印 NORMALIZED <draft_id>。

已 canonical 的行只打印 SKIPPED <draft_id>，不写库；重复执行幂等。
用法：DATABASE_URL=... python tools/normalize_existing.py
'''
from __future__ import annotations

import json
import sys
from pathlib import Path

# 直接 python tools/normalize_existing.py 时把仓库根加入导入路径
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sqlalchemy as sa  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.db import get_sessionmaker  # noqa: E402
from app.models.ops_event_plan_draft import OpsEventPlanDraft  # noqa: E402
from app.ops.canonical import canonical_text, persist_content  # noqa: E402


def target_text(draft: OpsEventPlanDraft) -> str:
    '''该行应有的规范化原文：content_text 优先，缺失或不可解析时退回 JSON 列。'''
    text = draft.content_text
    if isinstance(text, str):
        try:
            return canonical_text(json.loads(text))
        except (json.JSONDecodeError, TypeError):
            pass
    return canonical_text(dict(draft.content or {}))


def normalize_existing(session: Session) -> tuple[int, int]:
    '''重写所有非 canonical 的行；返回 (normalized, skipped)。'''
    normalized = 0
    skipped = 0
    rows = session.execute(
        sa.select(OpsEventPlanDraft).order_by(OpsEventPlanDraft.created_at)
    ).scalars().all()
    for draft in rows:
        target = target_text(draft)
        if draft.content_text == target:
            print('SKIPPED ' + str(draft.id))
            skipped += 1
            continue
        # 只走唯一写入口：写前/写后各校验一次规范化字节。
        persist_content(session, draft, target)
        print('NORMALIZED ' + str(draft.id))
        normalized += 1
    session.commit()
    return normalized, skipped


def main() -> int:
    session = get_sessionmaker()()
    try:
        normalize_existing(session)
    finally:
        session.close()
    print('RESULT: OK')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
