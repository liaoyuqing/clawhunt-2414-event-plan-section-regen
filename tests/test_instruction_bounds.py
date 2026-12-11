# 指令边界：按 Unicode 码点计数，>200/空串 422；不截断，不切开 emoji 或转义。
from __future__ import annotations

import json

import pytest

from app.ops.instruction_guard import InstructionError, sanitize_instruction
from tests.conftest import draft_path


def _instruction_block(prompt: str) -> str:
    return prompt.split('<user_instruction_json>', 1)[1].split('</user_instruction_json>', 1)[0]


def test_200_chinese_codepoints_pass_unchanged(client, draft_factory, app_state):
    text = '议' * 200
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': text})
    assert resp.status_code == 202, resp.text
    payload = json.loads(_instruction_block(app_state.model_gateway.calls[0].prompt))
    assert payload == {'user_instruction': text}
    assert len(payload['user_instruction']) == 200


def test_201_chinese_codepoints_return_422(client, draft_factory, app_state):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议' * 201})
    assert resp.status_code == 422, resp.text
    assert resp.json()['code'] == 'INSTRUCTION_TOO_LONG'
    assert app_state.model_gateway.call_count == 0


def test_emoji_and_unicode_escape_are_not_split(client, draft_factory, app_state):
    text = '😀' * 150 + '\\u4e2d' * 8
    assert len(text) == 198
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': text})
    assert resp.status_code == 202, resp.text
    payload = json.loads(_instruction_block(app_state.model_gateway.calls[0].prompt))
    assert payload == {'user_instruction': text}
    assert payload['user_instruction'].endswith('\\u4e2d')


def test_201_emoji_return_422(client, draft_factory):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '😀' * 201})
    assert resp.status_code == 422, resp.text
    assert resp.json()['code'] == 'INSTRUCTION_TOO_LONG'


def test_empty_instruction_is_rejected(client, draft_factory):
    draft = draft_factory(status='pending_review')
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': ''})
    assert resp.status_code == 422, resp.text
    assert resp.json()['code'] == 'INSTRUCTION_EMPTY'


def test_control_chars_become_spaces_but_tabs_and_newlines_kept():
    cleaned = sanitize_instruction('议\t\n\x00程')
    assert cleaned == '议\t\n 程'
    assert '\t' in cleaned and '\n' in cleaned
    assert '\x00' not in cleaned
    assert sanitize_instruction('a\u200bb') == 'a b'


def test_sanitizer_rejects_overlong_instead_of_truncating():
    with pytest.raises(InstructionError) as exc:
        sanitize_instruction('议' * 500)
    assert exc.value.code == 'INSTRUCTION_TOO_LONG'
    assert len(exc.value.message) > 0
