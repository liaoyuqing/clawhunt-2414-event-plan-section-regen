# 订单原文：把完整的当前稿作为只读上下文，只让模型输出目标章节。
#
# 断言对象是实际发给模型的 prompt 文本：<current_draft> 解析后必须与当前稿完全
# 相等（title/goal 与五个章节原文都在），不得出现任何遮蔽或脱敏占位符；端到端
# 202 后模型仍只改目标章节，其余 4 章节逐字节不变。
from __future__ import annotations

import copy
import json
import uuid

import pytest

from app.core.config import get_settings
from app.models import OpsEventPlanDraft
from app.ops.canonical import canonical_bytes
from app.ops.service import build_prompt_context
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT
from tests.test_other_sections_identical import assert_same_bytes_outside_span

SENTINELS = {
    'title': 'SENTINEL_TITLE_0a1',
    'goal': 'SENTINEL_GOAL_0b2',
    'agenda': 'SENTINEL_AGENDA_5a7',
    'roles': 'SENTINEL_ROLES_1c3',
    'materials': 'SENTINEL_MATERIALS_2d4',
    'promotion_plan': 'SENTINEL_PROMOTION_3e5',
    'risks': 'SENTINEL_RISKS_4f6',
}

NON_TARGET_SECTIONS = ('roles', 'materials', 'promotion_plan', 'risks')
ALL_SECTIONS = ('agenda', 'roles', 'materials', 'promotion_plan', 'risks')
PLACEHOLDERS = (
    '[REDACTED_NON_TARGET_SECTION]',
    '<PHONE>',
    '<ID>',
    '<EMAIL>',
    '<CARD>',
    '\\u003cPHONE\\u003e',
)


def sentinel_content() -> dict:
    content = copy.deepcopy(SAMPLE_CONTENT)
    content['title'] = SENTINELS['title']
    content['goal'] = SENTINELS['goal']
    content['agenda'][0]['purpose'] = SENTINELS['agenda']
    content['roles'][0]['tasks'][0] = SENTINELS['roles']
    content['materials'][0]['name'] = SENTINELS['materials']
    content['promotion_plan'][0]['content'] = SENTINELS['promotion_plan']
    content['risks'][0]['mitigation'] = SENTINELS['risks']
    return content


def prompt_for(content: dict, section: str = 'agenda') -> str:
    return build_prompt_context(
        section=section,
        instruction='议程压缩到 2 小时',
        current_content=content,
    )


def draft_block(prompt: str) -> dict:
    block = prompt.rsplit('<current_draft>', 1)[1].split('</current_draft>', 1)[0].strip()
    return json.loads(block)


def target_block(prompt: str):
    block = prompt.rsplit('<target_section>', 1)[1].split('</target_section>', 1)[0].strip()
    return json.loads(block)


@pytest.mark.parametrize('target', ALL_SECTIONS)
def test_every_target_section_receives_full_current_draft(target: str) -> None:
    content = sentinel_content()
    prompt = prompt_for(content, target)
    assert draft_block(prompt) == content, target
    assert target_block(prompt) == content[target], target
    for token in PLACEHOLDERS:
        assert token not in prompt, (target, token)


def test_title_and_goal_present_verbatim() -> None:
    prompt = prompt_for(sentinel_content())
    assert SENTINELS['title'] in prompt
    assert SENTINELS['goal'] in prompt


def test_all_non_target_section_bodies_present_verbatim() -> None:
    prompt = prompt_for(sentinel_content())
    for name in NON_TARGET_SECTIONS:
        assert SENTINELS[name] in prompt, name


def test_no_masking_or_redaction_placeholders_in_prompt() -> None:
    prompt = prompt_for(sentinel_content())
    for token in PLACEHOLDERS:
        assert token not in prompt, token
    assert '当前草稿骨架' not in prompt
    assert '已脱敏' not in prompt


def test_build_prompt_does_not_mutate_input_content() -> None:
    content = sentinel_content()
    snapshot = copy.deepcopy(content)
    prompt = prompt_for(content)
    assert content == snapshot
    assert draft_block(prompt) == snapshot


def test_regenerate_sends_full_draft_and_only_rewrites_target(client, draft_factory, db, app_state) -> None:
    content = sentinel_content()
    draft = draft_factory(status='pending_review', content=content)
    source = draft.content_text.encode('utf-8')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    assert draft_block(prompt) == content
    for name, sentinel in SENTINELS.items():
        assert sentinel in prompt, name
    for token in PLACEHOLDERS:
        assert token not in prompt, token
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(resp.json()['draft_id']))
    assert child is not None
    after = child.content_text.encode('utf-8')
    for name in NON_TARGET_SECTIONS:
        assert canonical_bytes(child.content[name]) == canonical_bytes(content[name]), name
        assert raw_section_slice(source, name) == raw_section_slice(after, name), name
    middle = assert_same_bytes_outside_span(source, after, 'agenda')
    assert middle != raw_section_slice(source, 'agenda')


def test_prompt_template_declares_full_current_draft_read_only_context() -> None:
    text = get_settings().prompt_template_path.read_text(encoding='utf-8')
    assert '完整当前稿（只读上下文' in text
    assert '当前草稿全文（只读上下文，原样给出；不得整体输出）' in text
    assert '[REDACTED_NON_TARGET_SECTION]' not in text
    assert '当前草稿骨架' not in text
    assert '已脱敏' not in text
