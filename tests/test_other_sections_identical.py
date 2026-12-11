# AC1 的字节判据：目标区间之外逐字节相同，其余章节 raw 字节切片相等、sha256 相同。
from __future__ import annotations

import hashlib
import json
import uuid

import pytest

from app.models import OpsEventPlanDraft
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

KEPT = ('roles', 'materials', 'promotion_plan', 'risks')


def _preview(raw: bytes, limit: int = 80) -> str:
    '''断言失败时的定位信息：长度 + 前 80 字节 + 后 80 字节的 repr。'''
    return (str(len(raw)) + 'B head=' + repr(raw[:limit])
            + ' tail=' + repr(raw[-limit:] if len(raw) > limit else b''))


def assert_same_bytes_outside_span(before: bytes, after: bytes, section: str) -> bytes:
    '''目标章节的值区间之外逐字节相同：只比字节，不做 JSON 语义归一化。

    判据用 after.startswith(head) / after.endswith(tail) 直接表达「外围字节没动」：
    目标章节变长/变短时，after 的前缀本来就应该与 before 的前缀等长；用长度切片
    after[:len(head)] 写出来容易被读成「按旧长度错位比较」，所以这里改用前后缀断言。
    断言失败时打印两侧长度与前后 80 字节，直接定位被改动的字节。
    '''
    text = before.decode('utf-8')
    start, end = top_level_spans(text)[section]
    head = text[:start].encode('utf-8')
    tail = text[end:].encode('utf-8')
    assert after.startswith(head), (
        '目标章节之前的前缀字节发生变化：head_len=' + str(len(head))
        + ' before=' + _preview(before) + ' after=' + _preview(after)
    )
    assert after.endswith(tail), (
        '目标章节之后的后缀字节发生变化：tail_len=' + str(len(tail))
        + ' before=' + _preview(before) + ' after=' + _preview(after)
    )
    assert len(after) >= len(head) + len(tail), '拼接结果比外围字节还短'
    return after[len(head):len(after) - len(tail)]


def test_other_sections_bytes_identical(client, draft_factory, db):
    draft = draft_factory(status='pending_review')
    source_text = draft.content_text
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(resp.json()['draft_id']))
    before = source_text.encode('utf-8')
    after = child.content_text.encode('utf-8')
    assert after != before
    # 目标章节的区间之外一律不动：新稿 = 前缀 + 新值字节 + 尾段。
    middle = assert_same_bytes_outside_span(before, after, 'agenda')
    assert json.loads(middle.decode('utf-8')) == child.content['agenda']
    for name in KEPT:
        left = raw_section_slice(before, name)
        right = raw_section_slice(after, name)
        assert left == right
        assert hashlib.sha256(left).hexdigest() == hashlib.sha256(right).hexdigest()


EXTRA_AGENDA_ITEM = {
    'start': '13:00',
    'end': '13:30',
    'title': '闭场与伴手礼发放',
    'purpose': '收尾与回访登记',
    'format': '自由交流',
    'owner_role': '运营经理',
}


def agenda_variant(variant: str) -> list[dict[str, object]]:
    '''目标章节的两种合法变体：增一条（变长）/ 每条标题各减 4 个字符（变短）。

    子 Schema 要求 agenda 至少 3 项、格式枚举固定，所以「变短」不能删条目，
    只能缩短条目内文本；两种变体都仍通过子 Schema 校验。
    '''
    base = SAMPLE_CONTENT['agenda']
    if variant == 'longer':
        return [dict(item) for item in base] + [dict(EXTRA_AGENDA_ITEM)]
    shortened = []
    for item in base:
        copy_item = dict(item)
        copy_item['title'] = str(copy_item['title'])[:-4]
        shortened.append(copy_item)
    return shortened


@pytest.mark.parametrize('variant', ['longer', 'shorter'])
def test_target_section_length_change_keeps_outside_bytes(client, draft_factory, db, app_state, variant):
    '''目标章节确实变长/变短时，外围字节仍逐字节相同（不是只测同长度替换）。'''
    draft = draft_factory(status='pending_review')
    source_text = draft.content_text
    value = agenda_variant(variant)
    app_state.model_gateway.forced_outputs['agenda'] = {'agenda': value}
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(resp.json()['draft_id']))
    before = source_text.encode('utf-8')
    after = child.content_text.encode('utf-8')
    middle = assert_same_bytes_outside_span(before, after, 'agenda')
    assert json.loads(middle.decode('utf-8')) == value
    assert child.content['agenda'] == value
    if variant == 'longer':
        assert len(after) > len(before)
    else:
        assert len(after) < len(before)
    for name in KEPT:
        assert raw_section_slice(before, name) == raw_section_slice(after, name)
