# outbox：与草稿同事务落库、worker 幂等投递、失败指数退避。
from __future__ import annotations

import hashlib
import uuid
import json
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from app.clients.review_queue import ReviewQueueItem, StubReviewQueue
from app.models.ops_event_plan_draft import OpsEventPlanDraft
from app.models.review_outbox import ReviewOutbox
from app.ops import service
from app.ops.outbox_worker import process_outbox
from app.ops.canonical import canonical_text
from app.ops.splice import splice_raw_content
from tests.conftest import seed_draft
from tests.fixtures import ORG_ID, SITE_ID, STAFF_ID


def _new_content(draft: OpsEventPlanDraft) -> dict:
    agenda = [dict(item) for item in draft.content['agenda']]
    agenda[0]['title'] = '开场与会员日介绍（重写）'
    return splice_raw_content(canonical_text(draft.content).encode('utf-8'), 'agenda', agenda)


def _new_text(draft: OpsEventPlanDraft) -> str:
    return canonical_text(_new_content(draft))


def _source_sha(draft: OpsEventPlanDraft) -> str:
    return hashlib.sha256(draft.content_text.encode('utf-8')).hexdigest()



def _counts(db) -> tuple[int, int]:
    drafts = db.scalar(sa.select(sa.func.count()).select_from(OpsEventPlanDraft))
    outboxes = db.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox))
    return int(drafts or 0), int(outboxes or 0)



def test_outbox_written_in_same_transaction(db):
    draft = seed_draft(db)
    before = _counts(db)
    new_draft, job, outbox = service._persist_new_draft(
        session=db,
        draft=draft,
        current_content=draft.content,
        new_content=_new_content(draft),
        new_content_text=_new_text(draft),
        section='agenda',
        instruction='回滚测试',
        parent_job_id=draft.parent_job_id or draft.job_id,
        staff=STAFF_ID,
        org=ORG_ID,
        site=SITE_ID,
        expected_source_sha256=_source_sha(draft),
    )
    assert new_draft.id and job.id and outbox.id
    assert _counts(db) == (before[0] + 1, before[1] + 1)
    db.rollback()
    assert _counts(db) == before



def test_outbox_worker_idempotent_redelivery(db):
    draft = seed_draft(db)
    new_draft, _job, outbox = service._persist_new_draft(
        session=db,
        draft=draft,
        current_content=draft.content,
        new_content=_new_content(draft),
        new_content_text=_new_text(draft),
        section='agenda',
        instruction='幂等测试',
        parent_job_id=draft.parent_job_id or draft.job_id,
        staff=STAFF_ID,
        org=ORG_ID,
        site=SITE_ID,
        expected_source_sha256=_source_sha(draft),
    )
    db.commit()
    queue = StubReviewQueue()
    first = process_outbox(db, queue)
    assert [row['status'] for row in first] == ['dispatched']
    assert len(queue.items) == 1
    second = process_outbox(db, queue)
    assert second == []
    assert len(queue.items) == 1
    stored = db.get(ReviewOutbox, outbox.id)
    assert stored.dispatched_at is not None
    assert stored.attempts == 0
    stored_draft = db.get(OpsEventPlanDraft, new_draft.id)
    assert stored_draft.review_queue_item_id == 'rq-1'



class FlakyReviewQueue(StubReviewQueue):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0


    def add_draft(self, item: ReviewQueueItem) -> str:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError('queue unavailable')
        return super().add_draft(item)



def test_outbox_retry_after_queue_failure(db):
    draft = seed_draft(db)
    _new_draft, _job, outbox = service._persist_new_draft(
        session=db,
        draft=draft,
        current_content=draft.content,
        new_content=_new_content(draft),
        new_content_text=_new_text(draft),
        section='agenda',
        instruction='退避测试',
        parent_job_id=draft.parent_job_id or draft.job_id,
        staff=STAFF_ID,
        org=ORG_ID,
        site=SITE_ID,
        expected_source_sha256=_source_sha(draft),
    )
    db.commit()
    queue = FlakyReviewQueue()
    now = datetime.now(timezone.utc)
    first = process_outbox(db, queue, now=now)
    assert first[0]['status'] == 'failed'
    assert first[0]['attempts'] == 1
    assert queue.items == []
    stored = db.get(ReviewOutbox, outbox.id)
    assert stored.dispatched_at is None
    assert stored.attempts == 1
    assert stored.next_attempt_at is not None
    second = process_outbox(db, queue, now=now + timedelta(seconds=5))
    assert second[0]['status'] == 'dispatched'
    assert len(queue.items) == 1
    stored = db.get(ReviewOutbox, outbox.id)
    assert stored.dispatched_at is not None
    assert stored.attempts == 1
