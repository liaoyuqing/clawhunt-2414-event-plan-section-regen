'''DB 层兜底：instruction 超过 200 字时直接 SQL 插入必须被数据库拒绝，且不落地。

两套库的拒绝路径不同，但结论一致（都是拒绝，都不是静默截断）：
- PostgreSQL 16：列类型 String(200) 即 varchar(200)，超长先被类型层拦下 → DataError；
- SQLite：VARCHAR 长度不强制，落在 CheckConstraint(length(instruction) <= 200) → IntegrityError。
用例同时接受两种异常，并断言表里没有多出这一行。
'''
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.exc import DataError, IntegrityError

from app.models import OpsEventPlanDraft


def test_instruction_length_enforced_at_db_layer(db):
    now = datetime.now(timezone.utc)
    statement = sa.text(
        'INSERT INTO ops_event_plan_draft ('
        ' id, org_id, site_id, created_at, created_by, updated_at, deleted_at,'
        ' job_id, status, title, content, content_text, instruction,'
        ' regenerated_sections, section_versions, review_queue_item_id'
        ') VALUES ('
        ' :id, :org_id, :site_id, :created_at, :created_by, :updated_at, NULL,'
        ' :job_id, :status, :title, :content, :content_text, :instruction,'
        ' :regenerated_sections, :section_versions, NULL'
        ')'
    )
    params = {
        'id': str(uuid.uuid4()),
        'org_id': 'org-demo',
        'site_id': 'site-demo',
        'created_at': now,
        'created_by': 'staff-demo',
        'updated_at': now,
        'job_id': str(uuid.uuid4()),
        'status': 'pending_review',
        'title': 'DB 约束用例',
        'content': '{}',
        'content_text': '{}',
        'instruction': '字' * 201,
        'regenerated_sections': '[]',
        'section_versions': '{}',
    }
    before = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))
    # PostgreSQL 走类型层 DataError，SQLite 走 CHECK 的 IntegrityError；两者都是拒绝。
    with pytest.raises((IntegrityError, DataError)):
        db.execute(statement, params)
    db.rollback()
    assert db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == before
    # 200 字正好是上限：同一语句换成长度合规的值必须写得进去（说明拒绝的是长度，不是别的）。
    ok = dict(params, id=str(uuid.uuid4()), job_id=str(uuid.uuid4()), instruction='字' * 200)
    db.execute(statement, ok)
    db.commit()
    assert db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == before + 1