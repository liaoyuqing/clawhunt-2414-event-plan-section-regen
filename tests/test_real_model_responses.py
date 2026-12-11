"""真实模型响应走完整校验链：解析 → 越界 → 子 Schema → 落库。"""
from __future__ import annotations

import uuid

from app.models.ops_event_plan_draft import OpsEventPlanDraft
from app.models.ops_job import OpsJob
from app.ops.event_plan_schema import subschema_for
from app.ops.section_validation import validate_section
from app.ops.service import parse_model_output
from tests.fixtures.real_model_responses import FENCED_JSON, NORMAL_JSON, OFFENDING_JSON


def _url(draft_id) -> str:
    return f'/api/ops/event-plans/{draft_id}/sections/agenda/regenerate'


def test_real_model_responses_pass_schema_pipeline(client, db, draft_factory):
    gateway = client.app.state.model_gateway

    # 1) 普通 JSON：解析后逐项过子 Schema，再经接口落库为新草稿。
    normal = parse_model_output(NORMAL_JSON)
    assert validate_section(subschema_for('agenda'), normal['agenda']) == []
    gateway.forced_outputs['agenda'] = NORMAL_JSON
    resp = client.post(_url(draft_factory().id), json={'instruction': '按真实响应重写'})
    assert resp.status_code == 202, resp.text
    assert resp.json()['content']['agenda'] == normal['agenda']

    # 2) Markdown 代码围栏：剥掉围栏后同样通过并落库。
    fenced = parse_model_output(FENCED_JSON)
    assert validate_section(subschema_for('agenda'), fenced['agenda']) == []
    gateway.forced_outputs['agenda'] = FENCED_JSON
    resp2 = client.post(_url(draft_factory().id), json={'instruction': '按真实响应重写'})
    assert resp2.status_code == 202, resp2.text
    assert resp2.json()['content']['agenda'] == fenced['agenda']

    # 3) 含多余键 risks 的越界输出：整份拒绝，只写 failed 任务，草稿数不变。
    offending_draft = draft_factory()
    db.expire_all()
    drafts_before = db.query(OpsEventPlanDraft).count()
    gateway.forced_outputs['agenda'] = OFFENDING_JSON
    resp3 = client.post(_url(offending_draft.id), json={'instruction': '按真实响应重写'})
    assert resp3.status_code == 502, resp3.text
    body = resp3.json()
    assert body['code'] == 'MODEL_OUTPUT_REJECTED'
    assert body['offending_keys'] == ['risks']
    db.expire_all()
    assert db.query(OpsEventPlanDraft).count() == drafts_before
    failed = db.get(OpsJob, uuid.UUID(body['job_id']))
    assert failed is not None and failed.status == 'failed'
