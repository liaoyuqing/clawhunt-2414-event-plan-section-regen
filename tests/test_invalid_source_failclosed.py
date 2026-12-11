# 畸形源稿 fail-closed：一律 400（带稳定 code），不建草稿、不扣配额、不投队列、不调模型。
#
# 三类畸形固定映射（见 app.ops.source_gate）：
# ① 重复顶层键 → DUPLICATE_TOP_LEVEL_KEY；
# ② 根非对象 / 非 UTF-8 / BOM / JSON 语法错误 → INVALID_SOURCE_DOCUMENT；
# ③ 尾随内容 / 缺章节 → UNPARSEABLE_SOURCE_DOCUMENT。
from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from app.core.errors import ApiError
from app.models import ModelCallQuota, OpsEventPlanDraft, ReviewOutbox
from app.ops import service
from app.ops.event_plan_schema import SECTIONS
from tests.conftest import draft_path

_FIVE = ', '.join('"' + name + '": []' for name in SECTIONS)

CASES = [
    ('trailing_comma', '{' + _FIVE + ',}', 'INVALID_SOURCE_DOCUMENT'),
    ('root_not_object', '[{' + _FIVE + '}]', 'INVALID_SOURCE_DOCUMENT'),
    ('duplicate_top_level_key', '{' + _FIVE + ', "agenda": []}', 'DUPLICATE_TOP_LEVEL_KEY'),
    ('trailing_data', '{' + _FIVE + '} tail', 'UNPARSEABLE_SOURCE_DOCUMENT'),
    ('missing_section', '{"agenda": [], "roles": [], "materials": []}', 'UNPARSEABLE_SOURCE_DOCUMENT'),
    ('bom', '\ufeff{' + _FIVE + '}', 'INVALID_SOURCE_DOCUMENT'),
]


def _counts(db) -> tuple[int, int, int]:
    db.expire_all()
    return (
        int(db.scalar(sa.select(sa.func.count()).select_from(OpsEventPlanDraft)) or 0),
        int(db.scalar(sa.select(sa.func.count()).select_from(ModelCallQuota)) or 0),
        int(db.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox)) or 0),
    )


@pytest.mark.parametrize('label,source,expected_code', CASES, ids=[case[0] for case in CASES])
def test_invalid_source_is_rejected_before_any_write(client, draft_factory, db, app_state, label, source, expected_code):
    draft = draft_factory(status='pending_review', content_text=source)
    before = _counts(db)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 400, (label, resp.status_code, resp.text)
    body = resp.json()
    assert body['code'] == expected_code, (label, body)
    assert body['detail']['code'] == expected_code, (label, body)
    # 零部分写入：没有新草稿、没有扣配额、没有投复核队列，也没有调模型。
    assert _counts(db) == before, label
    assert app_state.model_gateway.calls == [], label
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source, label
    after = _counts(db)
    print(
        f'FAILCLOSED case={label} status=400 code={body["code"]} '
        f'detail={body["detail"]["code"]} drafts_delta={after[0] - before[0]} '
        f'quota_delta={after[1] - before[1]} outbox_delta={after[2] - before[2]} '
        f'gateway_calls=0 source_bytes_unchanged=True'
    )


def test_lone_surrogate_source_is_invalid_document():
    '''孤代理字符无法编码成 UTF-8：同一门禁给出 400 INVALID_SOURCE_DOCUMENT，而不是 UnicodeEncodeError。'''
    with pytest.raises(ApiError) as excinfo:
        service._parse_source_text('{"agenda": "\ud800"}')
    assert excinfo.value.status_code == 400
    assert excinfo.value.code == 'INVALID_SOURCE_DOCUMENT'
    assert excinfo.value.detail['code'] == 'INVALID_SOURCE_DOCUMENT'
    print(f'FAILCLOSED case=lone_surrogate status=400 code={excinfo.value.code}')


def test_non_utf8_bytes_are_typed_by_scanner():
    '''字节层的非 UTF-8 输入由扫描器入口给出稳定错误码，不抛 UnicodeDecodeError。'''
    from app.ops.json_spans import JsonSpanError
    from app.ops.splice import raw_section_slice

    with pytest.raises(JsonSpanError) as excinfo:
        raw_section_slice(b'{"agenda": "\xff"}', 'agenda')
    assert excinfo.value.code == 'INVALID_UTF8'
    print(f'FAILCLOSED case=non_utf8_bytes scanner_code={excinfo.value.code}')


def test_gate_accepts_valid_noncanonical_text():
    '''同一门禁不误伤：合法但非 canonical 的文本原样通过，且五个章节都可定位。'''
    source = json.dumps({name: [] for name in SECTIONS}, ensure_ascii=False, indent=4)
    content, spans = service.gate_source_text(source)
    assert content == {name: [] for name in SECTIONS}
    assert set(spans) == set(SECTIONS)
    print('GATE valid_noncanonical accepted=True spans=5')

