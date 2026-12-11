# 数值排版与非有限数值矩阵（r45 判词 3 的可执行判据）。
#
# 标准库 json.loads 接受非标准数值（Infinity / -Infinity / NaN），而 1e400 这类**标准**
# 数字字面量会在解析后溢出成 inf；两者都会让 json.dumps 写出非法 JSON（Infinity/NaN）。
# 本文件从两侧钉死：
# A. 10 类合法数值排版源稿：重写成功、目标章节变化、其余 4 章节 raw_section_slice 与
#    sha256 逐字节相等、产物可 json.loads 两次且 strict_dumps 不抛错；
# B. 4 类非有限数值源稿：门禁 400 INVALID_SOURCE_DOCUMENT + detail.reason=non_finite_number，
#    草稿/配额/outbox 零增量、模型调用 0 次；
# C. 模型给出非有限数值：502 MODEL_OUTPUT_INVALID，不写库；strict_dumps/apply_section 本身
#    在序列化这一步就抛 502，Infinity 没有任何机会进入 content_text。
from __future__ import annotations

import hashlib
import json
import uuid

import pytest
import sqlalchemy as sa

from app.core.errors import ApiError
from app.models import ModelCallQuota, OpsEventPlanDraft, ReviewOutbox
from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import apply_section
from app.ops.splice import raw_section_slice
from app.ops.strict_json import strict_dumps
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

KEPT = tuple(name for name in SECTIONS if name != 'agenda')

# 10 类数值排版：字面量都是合法 JSON，只要求「按原文排版放行、重写不破坏其它字节」。
NUMERIC_CASES = [
    ('big_integer', '12345678901234567890'),
    ('underflow_1e_400', '1e-400'),
    ('negative_zero_int', '-0'),
    ('exponent_upper', '1E+2'),
    ('float_repr_tail', '0.30000000000000004'),
    ('near_max_double', '1e308'),
    ('trailing_zero', '1.50'),
    ('negative_zero_float', '-0.0'),
    ('plain_zero', '0'),
    ('plain_integer', '42'),
]

# 4 类非有限数值：3 个非标准字面量 + 1 个标准字面量（1e400 解析后溢出成 inf）。
NON_FINITE_CASES = [
    ('infinity', 'Infinity'),
    ('negative_infinity', '-Infinity'),
    ('nan', 'NaN'),
    ('overflow_1e400', '1e400'),
]


def _base_text() -> str:
    '''规范化排版的源稿文本（materials[0].quantity == 120）。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=False, indent=2, sort_keys=True)


def _source_with_quantity(token: str) -> str:
    '''只把 materials[0].quantity 的 120 换成给定数值字面量，其余字节一个不动。'''
    text = _base_text()
    needle = '"quantity": 120'
    assert text.count(needle) == 1, '夹具前提：materials[0].quantity 在规范化文本里唯一'
    return text.replace(needle, '"quantity": ' + token)


def _counts(db) -> tuple[int, int, int]:
    db.expire_all()
    return (
        int(db.scalar(sa.select(sa.func.count()).select_from(OpsEventPlanDraft)) or 0),
        int(db.scalar(sa.select(sa.func.count()).select_from(ModelCallQuota)) or 0),
        int(db.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox)) or 0),
    )


@pytest.mark.parametrize('label,token', NUMERIC_CASES, ids=[case[0] for case in NUMERIC_CASES])
def test_numeric_typography_source_rewrites_without_touching_other_sections(client, draft_factory, db, label, token):
    source = _source_with_quantity(token)
    draft = draft_factory(status='pending_review', content_text=source)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '按数值排版源稿重写议程'})
    assert resp.status_code == 202, (label, resp.status_code, resp.text)
    body = resp.json()
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None
    assert child.content_text is not None
    before = source.encode('utf-8')
    after = child.content_text.encode('utf-8')
    # 目标章节确实变化；其余 4 章节逐字节相同（raw_section_slice + sha256 双判据）。
    assert body['content']['agenda'] != SAMPLE_CONTENT['agenda'], label
    kept_ok = 0
    for name in KEPT:
        left = raw_section_slice(before, name)
        right = raw_section_slice(after, name)
        assert left == right, (label, name)
        assert hashlib.sha256(left).hexdigest() == hashlib.sha256(right).hexdigest(), (label, name)
        kept_ok += 1
    # 结果能 json.loads 两次：同一文本读两遍得到相等对象；strict_dumps 不抛错且可回读。
    first = json.loads(after.decode('utf-8'))
    second = json.loads(after.decode('utf-8'))
    assert first == second, label
    rebuilt = strict_dumps(first, indent=2, sort_keys=True)
    assert json.loads(rebuilt) == first, label
    assert json.loads(strict_dumps(child.content)) == child.content, label
    # 非法字面量一个都不能出现在落库文本里。
    text = after.decode('utf-8')
    for illegal in ('Infinity', '-Infinity', 'NaN'):
        assert illegal not in text, (label, illegal)
    print(
        f'NUMERIC {label} other_sections_byte_identical={kept_ok}/4 strict=True'
    )


@pytest.mark.parametrize('label,token', NON_FINITE_CASES, ids=[case[0] for case in NON_FINITE_CASES])
def test_non_finite_source_is_rejected_before_any_write(client, draft_factory, db, app_state, label, token):
    source = _source_with_quantity(token)
    draft = draft_factory(status='pending_review', content_text=source)
    before = _counts(db)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '源稿含非有限数值'})
    assert resp.status_code == 400, (label, resp.status_code, resp.text)
    body = resp.json()
    assert body['code'] == 'INVALID_SOURCE_DOCUMENT', (label, body)
    assert body['detail']['reason'] == 'non_finite_number', (label, body)
    # 零部分写入：无新草稿、未扣配额、未投队列、未调模型。
    assert _counts(db) == before, label
    assert app_state.model_gateway.calls == [], label
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source, label
    after = _counts(db)
    print(
        f'NUMERIC-SOURCE {label} status=400 reason=non_finite_number '
        f'drafts_delta={after[0] - before[0]} quota_delta={after[1] - before[1]} '
        f'outbox_delta={after[2] - before[2]} model_calls=0'
    )


def _materials_with(value) -> dict:
    items = json.loads(json.dumps(SAMPLE_CONTENT['materials']))
    items[0]['quantity'] = value
    return {'materials': items}


def test_model_non_finite_value_is_rejected_without_writing(client, draft_factory, db, app_state):
    '''模型给出 inf（已解析对象）→ 502 MODEL_OUTPUT_INVALID，草稿/配额/outbox 零增量。'''
    draft = draft_factory(status='pending_review')
    before = _counts(db)
    app_state.model_gateway.forced_outputs['materials'] = _materials_with(float('inf'))
    resp = client.post(draft_path(draft.id, 'materials'), json={'instruction': '物料数量按最终名单更新'})
    assert resp.status_code == 502, resp.text
    body = resp.json()
    assert body['code'] == 'MODEL_OUTPUT_INVALID', body
    assert body['detail']['reason'] == 'non_finite_number', body
    assert _counts(db) == before
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == draft.content_text
    print('NUMERIC model_inf status=502 code=MODEL_OUTPUT_INVALID reason=non_finite_number drafts_delta=0')


def test_model_non_finite_number_literal_overflow_is_rejected(client, draft_factory, db, app_state):
    '''模型输出文本里的 1e400 是标准字面量、不触发 parse_constant，解析后仍是 inf → 同一 502。'''
    draft = draft_factory(status='pending_review')
    before = _counts(db)
    app_state.model_gateway.forced_outputs['materials'] = (
        '{"materials": [{"name": "备用物料", "quantity": 1e400, "owner_role": "运营经理"}]}'
    )
    resp = client.post(draft_path(draft.id, 'materials'), json={'instruction': '物料数量按溢出值重试'})
    assert resp.status_code == 502, resp.text
    body = resp.json()
    assert body['code'] == 'MODEL_OUTPUT_INVALID', body
    assert body['detail']['reason'] == 'non_finite_number', body
    assert _counts(db) == before
    print('NUMERIC model_1e400 status=502 code=MODEL_OUTPUT_INVALID reason=non_finite_number drafts_delta=0')


def test_strict_dumps_and_splice_refuse_non_finite_values():
    '''序列化这一步就拒绝：strict_dumps 与拼接层都不产出含 Infinity 的文本。'''
    for value in (float('inf'), float('-inf'), float('nan')):
        with pytest.raises(ApiError) as excinfo:
            strict_dumps({'value': value})
        assert excinfo.value.status_code == 502
        assert excinfo.value.code == 'MODEL_OUTPUT_INVALID'
        assert excinfo.value.detail['reason'] == 'non_finite_number'
    source = json.dumps({name: [] for name in SECTIONS}, ensure_ascii=False)
    with pytest.raises(ApiError) as excinfo2:
        apply_section(source, 'agenda', [{'title': '含非有限数值的新值', 'quantity': float('inf')}])
    assert excinfo2.value.status_code == 502
    assert excinfo2.value.code == 'MODEL_OUTPUT_INVALID'
    # 对有限值仍然逐字节复用标准库写法（严格版不改变任何排版行为）。
    finite = {'b': [1, 2.5, -0.0], 'a': {'c': '中文'}}
    assert strict_dumps(finite, sort_keys=True, separators=(',', ':')) == json.dumps(
        finite, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')
    )
    print('NUMERIC strict_dumps inf/nan -> 502 MODEL_OUTPUT_INVALID reason=non_finite_number')
