# 安全：提示词只带目标章节原文，其余字段的值一律替换为固定占位。
#
# 断言对象是「实际发给模型的 prompt 文本」：每个非目标字段的原文哨兵都不出现，
# 只有目标章节的哨兵出现；端到端再跑一次 202，确认模型仍只改目标章节。
from __future__ import annotations

import copy
import json
import uuid

import pytest

from app.models import OpsEventPlanDraft
from app.ops.canonical import canonical_bytes
from app.ops.event_plan_schema import SECTIONS
from app.ops.prompt_redact import MASK, mask_non_target_fields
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

NON_TARGET = ('title', 'goal', 'roles', 'materials', 'promotion_plan', 'risks')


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


def agenda_prompt(content: dict) -> str:
    prompt, _ = build_prompt_context(section='agenda', instruction='议程压缩到 2 小时', current_content=content)
    return prompt


def draft_block(prompt: str) -> dict:
    block = prompt.split('<current_draft>', 1)[1].split('</current_draft>', 1)[0].strip()
    return json.loads(block)


@pytest.mark.parametrize('name', ['roles', 'materials', 'promotion_plan', 'risks'])
def test_non_target_section_body_absent(name: str) -> None:
    '''逐个断言被遮蔽章节的原文子串不出现在 prompt 里。'''
    prompt = agenda_prompt(sentinel_content())
    assert SENTINELS[name] not in prompt


def test_target_section_body_present() -> None:
    prompt = agenda_prompt(sentinel_content())
    assert SENTINELS['agenda'] in prompt


def test_title_and_goal_are_masked_too() -> None:
    '''title/goal 不是五个章节之一，但同样属于草稿私有内容，也必须遮蔽。'''
    prompt = agenda_prompt(sentinel_content())
    assert SENTINELS['title'] not in prompt
    assert SENTINELS['goal'] not in prompt


def test_skeleton_keeps_key_names_and_masks_every_non_target_value() -> None:
    skeleton = draft_block(agenda_prompt(sentinel_content()))
    assert set(skeleton) == set(SENTINELS), '顶层键名（结构骨架）必须保留'
    for name in SECTIONS:
        if name != 'agenda':
            assert skeleton[name] == MASK, name
    assert skeleton['title'] == MASK and skeleton['goal'] == MASK
    assert skeleton['agenda'] == sentinel_content()['agenda']


def test_mask_function_is_pure_and_keeps_target() -> None:
    content = sentinel_content()
    snapshot = copy.deepcopy(content)
    masked = mask_non_target_fields(content, 'agenda')
    assert content == snapshot, '不得修改入参'
    assert masked['agenda'] == content['agenda']
    assert masked['roles'] == MASK and masked['title'] == MASK


def test_regenerate_with_masked_prompt_only_rewrites_target(client, draft_factory, db, app_state) -> None:
    '''端到端：模型只拿到目标章节，仍能只改目标章节，其余 4 章节逐字节不变。'''
    content = sentinel_content()
    draft = draft_factory(status='pending_review', content=content)
    source = draft.content_text.encode('utf-8')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    assert SENTINELS['agenda'] in prompt
    for name in NON_TARGET:
        assert SENTINELS[name] not in prompt, name
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(resp.json()['draft_id']))
    after = child.content_text.encode('utf-8')
    for name in SECTIONS:
        if name == 'agenda':
            continue
        assert canonical_bytes(child.content[name]) == canonical_bytes(content[name]), name
        assert raw_section_slice(source, name) == raw_section_slice(after, name), name
    middle = assert_same_bytes_outside_span(source, after, 'agenda')
    assert middle != raw_section_slice(source, 'agenda')
