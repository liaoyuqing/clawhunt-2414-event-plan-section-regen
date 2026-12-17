# 提示词模板：真实文件入库、完整当前稿只读上下文 + 目标章节切片、只输出目标章节。
from __future__ import annotations

import json

from app.core.config import get_settings
from app.ops.canonical import canonical_bytes
from app.ops.event_plan_schema import SECTIONS
from app.ops.prompt_template import load_template, undeclared_variables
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


def test_prompt_sends_target_section_and_full_current_draft(client, draft_factory, app_state):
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
    # 完整当前稿原样进入只读上下文：目标章节与其它章节、title/goal 都能看到。
    assert SAMPLE_CONTENT['agenda'][0]['title'] in prompt
    assert SAMPLE_CONTENT['title'] in prompt
    assert SAMPLE_CONTENT['goal'] in prompt
    assert '统筹流程' in prompt
    assert '[REDACTED_NON_TARGET_SECTION]' not in prompt
    assert '当前草稿骨架' not in prompt
    assert '已脱敏' not in prompt


def test_prompt_sends_full_current_draft_with_all_keys(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    block = prompt.split('<current_draft>', 1)[1].split('</current_draft>', 1)[0].strip()
    current = json.loads(block)
    # 顶层键齐全（五章节 + title/goal），所有值都是当前稿原文而非占位。
    assert set(current) == set(SAMPLE_CONTENT)
    assert current['title'] == SAMPLE_CONTENT['title']
    assert current['goal'] == SAMPLE_CONTENT['goal']
    for name in SECTIONS:
        assert canonical_bytes(current[name]) == canonical_bytes(SAMPLE_CONTENT[name]), name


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


def test_prompt_parses_target_section_and_full_current_draft(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    client.post(draft_path(draft.id, 'agenda'), json={'instruction': '保持当前议程结构'})
    prompt = app_state.model_gateway.calls[0].prompt
    target = prompt.rsplit('<target_section>', 1)[1].split('</target_section>')[0].strip()
    assert json.loads(target) == SAMPLE_CONTENT['agenda']
    current = json.loads(prompt.rsplit('<current_draft>', 1)[1].split('</current_draft>')[0].strip())
    assert set(current) == set(SAMPLE_CONTENT)
    assert current['title'] == SAMPLE_CONTENT['title']
    assert current['goal'] == SAMPLE_CONTENT['goal']
    for name in SECTIONS:
        assert canonical_bytes(current[name]) == canonical_bytes(SAMPLE_CONTENT[name]), name
