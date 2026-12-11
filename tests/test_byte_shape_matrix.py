# AC1 逐字节保形的四类源稿矩阵：indent=2 / indent=4 / 键序未排序 / 中文 \uXXXX 转义。
# 每类都断言：目标章节变了、其余四章节各自的字节 sha256 与源稿相同、原稿一行不改。
from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from app.models import OpsEventPlanDraft
from app.ops.splice import raw_section_slice
from tests.conftest import draft_path
from tests.fixtures import OTHER_SECTIONS, SAMPLE_CONTENT


def indent_two() -> str:
    '''canonical 排版：indent=2、键序已排序、中文直出。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=False, indent=2, sort_keys=True)


def indent_four() -> str:
    '''既有草稿常见排版：indent=4，键序仍是源稿顺序。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=False, indent=4)


def _reverse_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _reverse_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [_reverse_keys(item) for item in value]
    return value


def unsorted_keys() -> str:
    '''顶层与嵌套对象键序倒序，indent=2：不是 canonical 字节。'''
    return json.dumps(_reverse_keys(SAMPLE_CONTENT), ensure_ascii=False, indent=2)


def unicode_escaped() -> str:
    r'''中文全部写成 \uXXXX 转义（ensure_ascii=True），indent=2。'''
    return json.dumps(SAMPLE_CONTENT, ensure_ascii=True, indent=2)


SOURCES: list[tuple[str, Callable[[], str]]] = [
    ('indent2', indent_two),
    ('indent4', indent_four),
    ('unsorted', unsorted_keys),
    ('uescaped', unicode_escaped),
]


def _sha(raw: bytes, section: str) -> str:
    return hashlib.sha256(raw_section_slice(raw, section)).hexdigest()


def _regenerate(client, draft: OpsEventPlanDraft) -> dict[str, Any]:
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 202, resp.text
    return resp.json()


def _child_text(db, body: dict[str, Any]) -> str:
    db.expire_all()
    child = db.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
    assert child is not None and isinstance(child.content_text, str)
    return child.content_text


@pytest.mark.parametrize('name,source_factory', SOURCES, ids=[name for name, _ in SOURCES])
def test_unchanged_sections_byte_identical(client, draft_factory, db, name, source_factory, capsys) -> None:
    source = source_factory()
    draft = draft_factory(status='pending_review', content_text=source)
    body = _regenerate(client, draft)
    child_text = _child_text(db, body)
    before = source.encode('utf-8')
    after = child_text.encode('utf-8')

    # ① 目标章节确实变了：字节区间不同，且新值是模型返回的那一份。
    assert raw_section_slice(before, 'agenda') != raw_section_slice(after, 'agenda')
    assert json.loads(child_text)['agenda'] == body['content']['agenda']

    # ② 其余四个章节逐个比对字节；BYTE_SHAPE_VERBOSE=1 时打印实测 sha256 供取证引用。
    # 取证时由 pytest 命令带上该环境变量单独跑一遍，输出落到 evidence 日志。
    if os.environ.get('BYTE_SHAPE_VERBOSE') == '1':
        with capsys.disabled():
            print('\nSOURCE=' + name)
            for section in OTHER_SECTIONS:
                left = _sha(before, section)
                right = _sha(after, section)
                print('KEPT ' + section + ' src=' + left + ' new=' + right + ' EQ=' + str(left == right))
    for section in OTHER_SECTIONS:
        assert raw_section_slice(before, section) == raw_section_slice(after, section), section
        assert _sha(before, section) == _sha(after, section), section
        # 响应里的字节哈希与源稿一致：接口自己把保形判据暴露出来，不用只靠测试兜底。
        assert body['section_byte_hashes'][section] == _sha(before, section), section

    # ③ 原稿一行不改：DB 里仍是入站时的原始字节。
    db.expire_all()
    assert db.get(OpsEventPlanDraft, draft.id).content_text == source


@pytest.mark.parametrize('name,source_factory', SOURCES, ids=[name for name, _ in SOURCES])
def test_source_layout_survives_regeneration(client, draft_factory, db, name, source_factory) -> None:
    '''源稿的排版特征被原样保留：新稿只是那一章的字节被替换，排版风格不变。'''
    source = source_factory()
    draft = draft_factory(status='pending_review', content_text=source)
    body = _regenerate(client, draft)
    child_text = _child_text(db, body)
    if name == 'indent4':
        assert '\n    "title"' in child_text
        assert '\n  "title"' not in child_text
    if name == 'indent2':
        assert '\n  "title"' in child_text
    if name == 'unsorted':
        assert list(json.loads(child_text)) == list(json.loads(source))
        assert list(json.loads(child_text)) != sorted(json.loads(source))
    if name == 'uescaped':
        # 转义写法保留：新稿里中文仍是 \uXXXX，没有被改成直出。
        assert '\\u' in child_text
        assert '会员' not in child_text
