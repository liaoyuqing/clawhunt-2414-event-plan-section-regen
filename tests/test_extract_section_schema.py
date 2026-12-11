# 子 Schema 抽取工具：五个章节都能抽出可独立校验、无残留 $ref 的子 Schema。
from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import sqlalchemy as sa
from jsonschema import Draft202012Validator

from app.models import OpsEventPlanDraft, ReviewOutbox
from tests.conftest import draft_path
from tools.extract_section_schema import extract

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools' / 'extract_section_schema.py'
SECTIONS = ('agenda', 'roles', 'materials', 'promotion_plan', 'risks')

# 三条必填字段齐全的议程项：结构合法，只缺 owner_role 这一必填字段。
AGENDA_WITHOUT_OWNER = [
    {'start': '10:00', 'end': '10:30', 'title': '主题分享', 'format': '分享'},
    {'start': '10:30', 'end': '11:00', 'title': '抽奖互动', 'format': '互动'},
    {'start': '11:00', 'end': '11:30', 'title': '自由交流', 'format': '交流'},
]


def test_extract_section_schema_all_five():
    for section in SECTIONS:
        sub = extract(section)
        assert sub['type'] == 'array'
        assert sub['items']['type'] == 'object'
        assert '$defs' not in sub
        assert '$ref' not in json.dumps(sub, ensure_ascii=False)
        assert sub['items']['required']
        Draft202012Validator.check_schema(sub)


def test_unknown_section_exits_2():
    proc = subprocess.run(
        [sys.executable, str(TOOL), 'nope'],
        capture_output=True, text=True, encoding='utf-8',
    )
    assert proc.returncode == 2
    assert 'RESULT: FAIL section=nope reason=unknown_section' in proc.stdout


def test_invalid_model_output_returns_502(client, draft_factory, app_state, db):
    app_state.model_gateway.forced_outputs['agenda'] = {'agenda': AGENDA_WITHOUT_OWNER}
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 502, resp.text
    body = resp.json()
    assert body['code'] == 'MODEL_OUTPUT_INVALID'
    assert body['detail']['section'] == 'agenda'
    assert body['detail']['path'].startswith('/0')
    db.expire_all()
    children = db.scalar(
        sa.select(sa.func.count()).select_from(OpsEventPlanDraft).where(
            OpsEventPlanDraft.parent_draft_id == draft.id
        )
    )
    assert children == 0
    assert db.scalar(sa.select(sa.func.count()).select_from(ReviewOutbox)) == 0
