# AC4：重写前后原草稿内容不变（单元测试断言）。
from __future__ import annotations

import copy
import hashlib
import json

from app.ops.canonical import canonical_bytes, canonical_text
from app.ops.splice import splice_raw_text
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT


def _row_snapshot(row) -> dict:
    '''按列快照：包含 id/org/site/审计列与 JSON 列，逐列比较。'''
    return {column.name: copy.deepcopy(getattr(row, column.name)) for column in row.__table__.columns}


def test_source_draft_object_is_not_mutated_by_splice():
    original = json.loads(json.dumps(SAMPLE_CONTENT))
    snapshot = canonical_bytes(original)
    new_agenda = [
        {
            'start': '09:30',
            'end': '10:30',
            'title': '新议程',
            'format': '开场',
            'owner_role': '主持人',
        }
    ]
    spliced = json.loads(splice_raw_text(canonical_text(original).encode('utf-8'), 'agenda', new_agenda))
    assert canonical_bytes(original) == snapshot
    assert original == SAMPLE_CONTENT
    assert spliced is not original


def test_source_draft_unchanged_after_regenerate(db, client, draft_factory):
    '''原稿整行所有列 + raw_content 原始字节 + sha256 前后完全一致。'''
    from app.models import OpsEventPlanDraft
    from sqlalchemy import func, select

    draft = draft_factory(status='pending_review')
    before = _row_snapshot(draft)
    before_sha256 = hashlib.sha256(before['content_text'].encode('utf-8')).hexdigest()
    before_count = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))

    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text

    db.expire_all()
    again = db.get(OpsEventPlanDraft, draft.id)
    assert again is not None
    after = _row_snapshot(again)
    assert after == before
    assert hashlib.sha256(again.content_text.encode('utf-8')).hexdigest() == before_sha256
    after_count = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))
    assert after_count == before_count + 1


def test_ac4_only_new_row_inserted(db, client, draft_factory):
    '''表里只多一行，且其 parent_job_id 指向本次 job、status=pending_review。'''
    from sqlalchemy import select

    from app.models import OpsEventPlanDraft

    draft = draft_factory(status='pending_review')
    before_ids = {row.id for row in db.execute(select(OpsEventPlanDraft)).scalars().all()}

    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    body = resp.json()

    db.expire_all()
    rows = db.execute(select(OpsEventPlanDraft)).scalars().all()
    new_rows = [row for row in rows if row.id not in before_ids]
    assert len(rows) == len(before_ids) + 1
    assert len(new_rows) == 1
    new_row = new_rows[0]
    assert str(new_row.id) == body['draft_id']
    assert new_row.status == 'pending_review'
    assert str(new_row.parent_job_id) == body['parent_job_id']
    assert str(new_row.parent_draft_id) == str(draft.id)
    assert list(new_row.regenerated_sections) == ['agenda']


def test_new_draft_is_a_separate_row_in_pending_review(db, client, draft_factory):
    '''兼容旧名：只新增一行，原稿仍在。'''
    from sqlalchemy import select

    from app.models import OpsEventPlanDraft

    draft = draft_factory(status='pending_review')
    before = db.scalar(select(OpsEventPlanDraft).where(OpsEventPlanDraft.id == draft.id))
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    db.expire_all()
    again = db.scalar(select(OpsEventPlanDraft).where(OpsEventPlanDraft.id == draft.id))
    assert again is not None
    assert again.id == before.id
    assert again.status == 'pending_review'
