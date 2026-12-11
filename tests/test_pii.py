# 最小上下文 + PII 脱敏：原值不出网、其它章节正文不进提示词、计数可核对。
from __future__ import annotations

import copy
import json

from app.ops.event_plan_schema import subschema_for
from app.ops.service import build_prompt_context
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

PHONE = '13800138000'
ID_CARD = '11010519491231002X'
EMAIL = 'ops-demo@example.com'


def pii_content() -> dict:
    content = copy.deepcopy(SAMPLE_CONTENT)
    content['agenda'][0]['purpose'] = '拨打 ' + PHONE + ' 确认到场'
    content['roles'][0]['tasks'].append('核对证件 ' + ID_CARD)
    content['promotion_plan'][0]['content'] = '报名邮件发至 ' + EMAIL
    return content


def test_build_prompt_redacts_all_pii_and_counts_hits():
    content = pii_content()
    prompt, counts = build_prompt_context(
        section='agenda', instruction='议程压缩到 2 小时', current_content=content
    )
    for raw in (PHONE, ID_CARD, EMAIL):
        assert raw not in prompt, raw
    assert counts == {'ID': 1, 'PHONE': 1, 'EMAIL': 1}
    assert '\\u003cPHONE\\u003e' in prompt


def test_prompt_masks_other_section_bodies_and_redacts_pii():
    prompt, _ = build_prompt_context(
        section='agenda', instruction='议程压缩', current_content=pii_content()
    )
    # 非目标章节正文不进提示词：连正文都看不到，更不会出现其中的 PII。
    assert '统筹流程' not in prompt
    assert '主题材料制作' not in prompt
    assert '现场到场人数不足' not in prompt
    assert '[REDACTED_NON_TARGET_SECTION]' in prompt
    assert PHONE not in prompt and ID_CARD not in prompt and EMAIL not in prompt
    assert '<current_draft>' in prompt and '</current_draft>' in prompt


def test_instruction_pii_is_redacted_too():
    prompt, counts = build_prompt_context(
        section='agenda', instruction='把主持人电话改成 ' + PHONE, current_content=SAMPLE_CONTENT
    )
    assert PHONE not in prompt
    assert counts.get('PHONE') == 1


def test_request_time_prompt_contains_no_raw_pii(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review', content=pii_content())
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    prompt = app_state.model_gateway.calls[0].prompt
    for raw in (PHONE, ID_CARD, EMAIL):
        assert raw not in prompt, raw
    parsed, counts = build_prompt_context(
        section='agenda',
        instruction='议程压缩到 2 小时',
        current_content=draft.content,
        sub_schema=subschema_for('agenda'),
    )
    assert json.dumps(counts, sort_keys=True) == json.dumps({'ID': 1, 'PHONE': 1, 'EMAIL': 1}, sort_keys=True)

def test_redaction_applies_per_field_before_serialization():
    # 字段内其余文字原样保留、只有 PII 子串被替换：说明是按字段值替换，不是整串正则误伤。
    content = pii_content()
    prompt, counts = build_prompt_context(section='agenda', instruction='议程压缩', current_content=content)
    assert counts == {'ID': 1, 'PHONE': 1, 'EMAIL': 1}
    assert '拨打 \\u003cPHONE\\u003e 确认到场' in prompt
    assert content['agenda'][0]['purpose'] == '拨打 ' + PHONE + ' 确认到场'
