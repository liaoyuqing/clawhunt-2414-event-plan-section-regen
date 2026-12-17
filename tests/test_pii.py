# 完整当前稿 + PII 原文：订单要求完整当前稿作为只读上下文，含 PII 的字段也原样进入
# prompt，不替换占位符、不回填；端到端仍只改目标章节，其余 4 章节逐字节不变。
from __future__ import annotations

import copy
import json
import uuid

from app.models import OpsEventPlanDraft
from app.ops.canonical import canonical_bytes
from app.ops.event_plan_schema import SECTIONS
from app.ops.service import build_prompt_context
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

PHONE = '13800138000'
ID_CARD = '11010519491231002X'
EMAIL = 'ops-demo@example.com'
CARD = '4111111111111111'
RAW_PII = (PHONE, ID_CARD, EMAIL, CARD)
PLACEHOLDERS = (
    '[REDACTED_NON_TARGET_SECTION]',
    '<PHONE>',
    '<ID>',
    '<EMAIL>',
    '<CARD>',
    '\\u003cPHONE\\u003e',
)


def pii_content() -> dict:
    content = copy.deepcopy(SAMPLE_CONTENT)
    content['agenda'][0]['purpose'] = '拨打 ' + PHONE + ' 确认到场'
    content['roles'][0]['tasks'].append('核对证件 ' + ID_CARD)
    content['promotion_plan'][0]['content'] = '报名邮件发至 ' + EMAIL
    content['materials'][0]['name'] = '签到物料包，备用卡 ' + CARD
    return content


def draft_block(prompt: str) -> dict:
    block = prompt.rsplit('<current_draft>', 1)[1].split('</current_draft>', 1)[0].strip()
    return json.loads(block)


def test_prompt_contains_full_draft_with_raw_pii_verbatim() -> None:
    content = pii_content()
    prompt = build_prompt_context(section='agenda', instruction='议程压缩到 2 小时', current_content=content)
    assert draft_block(prompt) == content
    for raw in RAW_PII:
        assert raw in prompt, raw
    for token in PLACEHOLDERS:
        assert token not in prompt, token


def test_other_section_bodies_with_pii_are_present() -> None:
    prompt = build_prompt_context(section='agenda', instruction='议程压缩', current_content=pii_content())
    for text in ('统筹流程', '主题材料制作', '现场到场人数不足'):
        assert text in prompt, text
    assert '核对证件 ' + ID_CARD in prompt
    assert '报名邮件发至 ' + EMAIL in prompt
    assert '备用卡 ' + CARD in prompt


def test_instruction_pii_is_kept_verbatim() -> None:
    instruction = '把主持人电话改成 ' + PHONE
    prompt = build_prompt_context(section='agenda', instruction=instruction, current_content=SAMPLE_CONTENT)
    block = prompt.split('<user_instruction_json>', 1)[1].split('</user_instruction_json>', 1)[0]
    assert json.loads(block)['user_instruction'] == instruction
    assert PHONE in block
    assert '<PHONE>' not in prompt and '\\u003cPHONE\\u003e' not in prompt


def test_request_time_prompt_contains_full_draft_with_raw_pii(client, draft_factory, db, app_state) -> None:
    content = pii_content()
    draft = draft_factory(status='pending_review', content=content)
    source = draft.content_text.encode('utf-8')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    assert draft_block(prompt) == content
    for raw in RAW_PII:
        assert raw in prompt, raw
    for token in PLACEHOLDERS:
        assert token not in prompt, token
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(resp.json()['draft_id']))
    assert child is not None
    after = child.content_text.encode('utf-8')
    for name in SECTIONS:
        if name == 'agenda':
            continue
        assert canonical_bytes(child.content[name]) == canonical_bytes(content[name]), name
        assert raw_section_slice(source, name) == raw_section_slice(after, name), name
    assert raw_section_slice(source, 'agenda') != raw_section_slice(after, 'agenda')


def test_ordinary_identifiers_and_bank_card_kept_byte_for_byte() -> None:
    content = pii_content()
    ordinary = (
        '订单号 202612091234567891，金额 1234567890，'
        '时间 2026-12-09T15:00:00+08:00，批次 BATCH-20261209-001'
    )
    content['title'] = ordinary
    prompt = build_prompt_context(section='agenda', instruction='议程压缩', current_content=content)
    assert draft_block(prompt) == content
    assert ordinary in prompt
    assert '拨打 ' + PHONE in prompt
    assert '核对证件 ' + ID_CARD in prompt
    assert '备用卡 ' + CARD in prompt
