# r46 防呆：拼接完成、写库之前源稿 content_text 被另一 session 改写 → 409，且不新增草稿。
#
# 竞争窗口：读源稿 → 调模型（最长 30s）→ 拼接 → 写库。行锁只约束同样走本服务加锁
# 路径的写者；管理后台/补偿脚本等直接改库时，源稿内容可能在长调用期间变化。
# 本文件用「在 splice 返回后、_persist_new_draft 重读前」改写 content_text 的方式，
# 把该窗口变成可复现的断言；另用一条不注入改写的顺序用例证明正常路径仍是 202。
from __future__ import annotations

import contextlib
import hashlib
import uuid

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import sessionmaker

from app.models import OpsEventPlanDraft
from app.ops import service
from app.ops.canonical import canonical_text
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT


def _draft_count(db) -> int:
    return int(db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) or 0)


def test_source_changed_between_splice_and_persist_returns_409(
    client, db, draft_factory, engine, monkeypatch,
):
    '''另一 session 在拼接与写库之间改写源稿 → 409 SOURCE_CHANGED_SINCE_READ，新草稿数 0。'''
    if engine.dialect.name != 'sqlite':
        pytest.skip('该竞争用单连接内存 SQLite 才可复现；PG 上源稿行由 FOR UPDATE 串行，写者改不动')
    draft = draft_factory(status='pending_review')
    before_count = _draft_count(db)
    before_text = draft.content_text
    assert isinstance(before_text, str)
    changed_text = canonical_text({**SAMPLE_CONTENT, 'roles': []})
    assert changed_text != before_text

    # 另一个 Session（共享同一内存库连接）：只 flush 不 commit，改写立即可见，
    # 但不提前提交本请求的事务——整笔回滚后源稿仍是原字节。
    rival = sessionmaker(bind=engine, expire_on_commit=False, future=True)()
    real_splice = service.splice_raw_text

    def splice_then_change_source(raw, section, value):
        text = real_splice(raw, section, value)
        rival.execute(
            update(OpsEventPlanDraft)
            .where(OpsEventPlanDraft.id == draft.id)
            .values(content_text=changed_text)
        )
        rival.flush()
        return text

    monkeypatch.setattr(service, 'splice_raw_text', splice_then_change_source)
    try:
        resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    finally:
        with contextlib.suppress(Exception):
            rival.close()

    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body['code'] == 'SOURCE_CHANGED_SINCE_READ', body
    detail = body['detail']
    expected_before = hashlib.sha256(before_text.encode('utf-8')).hexdigest()[:16]
    expected_after = hashlib.sha256(changed_text.encode('utf-8')).hexdigest()[:16]
    assert detail['before_sha256'] == expected_before, detail
    assert detail['after_sha256'] == expected_after, detail
    assert len(detail['before_sha256']) == 16 and len(detail['after_sha256']) == 16
    assert detail['before_sha256'] != detail['after_sha256']

    db.expire_all()
    assert _draft_count(db) == before_count, '409 之后不得留下新草稿'
    assert db.get(OpsEventPlanDraft, draft.id).content_text == before_text, '源稿必须保持原字节'
    print(
        'SOURCE_CHANGED status=409 code=SOURCE_CHANGED_SINCE_READ '
        'before=' + detail['before_sha256'] + ' after=' + detail['after_sha256']
        + ' new_drafts=0 source_unchanged=True'
    )


def test_sequential_rewrite_without_change_still_returns_202(client, db, draft_factory):
    '''顺序对照：源稿没有中途改动时，同一路径正常 202 并只多出一条子草稿。'''
    draft = draft_factory(status='pending_review')
    before_count = _draft_count(db)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert _draft_count(db) == before_count + 1
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None and child.parent_draft_id == draft.id
    assert child.content_text != draft.content_text
    print('SOURCE_GUARD_SEQUENTIAL status=202 new_drafts=1 parent_linked=True source_unchanged=True')
