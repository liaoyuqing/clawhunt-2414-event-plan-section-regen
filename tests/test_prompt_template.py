# 提示词模板：真实文件入库、只送目标章节原文 + 键名骨架、只输出目标章节。
from __future__ import annotations

import json

from app.core.config import get_settings
from app.ops.event_plan_schema import SECTIONS
from app.ops.prompt_redact import MASK
from app.ops.prompt_template import load_template, undeclared_variables
from app.ops.canonical import canonical_bytes
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT


def test_template_file_exists_and_declares_variables():
    path = get_settings().prompt_template_path
    assert path.is_file(), str(path)
    template = load_template(path)
    assert template.feature_code == 'ops.event_plan_section'
    assert template.schema_id == 'ops.event_plan'
    assert template.version == 'v1'
    assert set(template.variables) == {
        'section',
        'section_label',
        'instruction',
        'target_section',
        'current_draft_json',
        'sub_schema',
    }
    assert undeclared_variables(path) == []


def test_prompt_sends_target_section_and_masked_skeleton(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    calls = app_state.model_gateway.calls
    assert len(calls) == 1
    prompt = calls[0].prompt
    assert '<target_section>' in prompt
    assert '</target_section>' in prompt
    assert '<current_draft>' in prompt
    assert '</current_draft>' in prompt
    instruction_block = prompt.split('<user_instruction_json>', 1)[1].split('</user_instruction_json>', 1)[0]
    assert json.loads(instruction_block)['user_instruction'] == '议程压缩到 2 小时'
    assert '只输出目标章节的一个 JSON 对象' in prompt
    # 只有目标章节原文出网：其它章节与 title/goal 都只剩占位串。
    assert SAMPLE_CONTENT['agenda'][0]['title'] in prompt
    assert SAMPLE_CONTENT['title'] not in prompt
    assert '统筹流程' not in prompt
    assert MASK in prompt


def test_prompt_sends_draft_skeleton_with_all_five_keys(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    block = prompt.split('<current_draft>', 1)[1].split('</current_draft>', 1)[0].strip()
    current = json.loads(block)
    # 键名骨架保留（五章节 + title/goal 都在），值只有目标章节是真的。
    for name in SECTIONS:
        if name == 'agenda':
            assert canonical_bytes(current[name]) == canonical_bytes(SAMPLE_CONTENT[name]), name
        else:
            assert current[name] == MASK, name
    assert current['title'] == MASK and current['goal'] == MASK


def test_model_called_exactly_once_with_target_section_only(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'roles'), json={'instruction': '分工再精简'})
    assert resp.status_code == 202, resp.text
    calls = app_state.model_gateway.calls
    assert len(calls) == 1
    assert calls[0].section == 'roles'
    assert calls[0].feature_code == 'ops.event_plan_section'
    assert calls[0].schema_id == 'ops.event_plan'
    assert calls[0].sub_schema['$id'].endswith('.roles.json')


def test_prompt_parses_target_section_and_current_draft(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    client.post(draft_path(draft.id, 'agenda'), json={'instruction': '保持当前议程结构'})
    prompt = app_state.model_gateway.calls[0].prompt
    target = prompt.rsplit('<target_section>', 1)[1].split('</target_section>')[0].strip()
    assert json.loads(target) == SAMPLE_CONTENT['agenda']
    current = json.loads(prompt.rsplit('<current_draft>', 1)[1].split('</current_draft>')[0].strip())
    assert set(current) >= set(SECTIONS)
    for name in SECTIONS:
        if name == 'agenda':
            assert canonical_bytes(current[name]) == canonical_bytes(SAMPLE_CONTENT[name]), name
        else:
            assert current[name] == MASK, name
