# 输出只进复核队列：不得直接对外发送；新草稿入队、原稿不入队。
from __future__ import annotations

import uuid

import sqlalchemy as sa

from app.clients.review_queue import HttpReviewQueue, ReviewQueueItem, StubReviewQueue
from app.models.review_outbox import ReviewOutbox
from app.ops.outbox_worker import process_outbox
from tests.conftest import draft_path


def test_new_draft_is_pushed_to_review_queue(client, draft_factory, app_state, db):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert app_state.review_queue.items == []
    outbox = db.scalar(sa.select(ReviewOutbox).where(ReviewOutbox.draft_id == draft.id))
    assert outbox is None  # 原稿没有 outbox
    outbox = db.scalar(
        sa.select(ReviewOutbox).where(ReviewOutbox.draft_id == uuid.UUID(body['draft_id']))
    )
    assert outbox is not None
    assert str(outbox.draft_id) == body['draft_id']
    assert body['outbox_id'] == str(outbox.id)
    assert body['review_queue_item_id'] == ''
    results = process_outbox(db, app_state.review_queue)
    assert results[0]['status'] == 'dispatched'
    items = app_state.review_queue.items
    assert len(items) == 1
    item = items[0]
    assert item.draft_id == body['draft_id']
    assert item.parent_draft_id == str(draft.id)
    assert item.section == 'agenda'
    assert item.review_level == 'L1'
    assert results[0]['review_queue_item_id'] == 'rq-1'


def test_review_queue_client_has_no_outbound_send_method():
    for cls in (StubReviewQueue, HttpReviewQueue):
        forbidden = [name for name in dir(cls) if any(k in name.lower() for k in ('send', 'publish', 'emit', 'deliver', 'push'))]
        assert forbidden == [], (cls.__name__, forbidden)


def test_review_queue_item_carries_parent_linkage():
    item = ReviewQueueItem(
        draft_id='d2',
        job_id='j2',
        parent_job_id='j1',
        parent_draft_id='d1',
        section='risks',
        content={'risks': []},
    )
    assert item.parent_job_id == 'j1'
    assert item.parent_draft_id == 'd1'
    assert item.section == 'risks'
