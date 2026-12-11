# 字节拼接 fuzz：50 组覆盖 缩进 0/2/4 × ASCII 转义 × 尾随换行，目标区间外逐字节不变且幂等。
from __future__ import annotations

import copy
import json
import random

from app.ops.event_plan_schema import SECTIONS
from app.ops.json_spans import top_level_spans
from app.ops.splice import raw_section_slice, splice_raw_bytes
from tests.conftest import draft_path
from tests.fixtures import SAMPLE_CONTENT

SEED = 20261209
CASES = 50
TARGET = 'roles'
KEPT = ('agenda', 'materials', 'promotion_plan', 'risks')
CHARS = ('abcXYZ0123' '中文议程角色物料' '😀🎉🚀' '{}[]' '"' '\n\t' '\\' '，。')
# 缩进 0/2/4 × ensure_ascii 开关：18 种排版组合在 50 组里至少各出现两次。
LAYOUTS = ((None, True), (None, False), (2, True), (2, False), (4, True), (4, False))
TAILS = ('', '\n', '\n\n')


def _text() -> str:
    return ''.join(random.choice(CHARS) for _ in range(random.randint(0, 32)))


def _value() -> list[dict]:
    return [
        {'role': _text(), 'nested': {'tags': [_text(), {'x': [1, 2, 3]}]}}
        for _ in range(random.randint(1, 3))
    ]


def _render(base: dict, layout: tuple, tail: str) -> bytes:
    '''按给定排版渲染原文：缩进 0/2/4、键序打乱、ASCII 转义开关、0–2 个尾随换行。'''
    indent, ensure_ascii = layout
    if indent is None:
        text = json.dumps(base, ensure_ascii=ensure_ascii, separators=(',', ':'))
    else:
        text = json.dumps(base, indent=indent, ensure_ascii=ensure_ascii)
    return (text + tail).encode('utf-8')


def test_splice_fuzz_50_cases(capsys) -> None:
    random.seed(SEED)
    stable = 0
    idempotent = 0
    for index in range(CASES):
        items = list(SAMPLE_CONTENT.items())
        random.shuffle(items)
        base = dict(items)
        raw = _render(base, LAYOUTS[index % len(LAYOUTS)], TAILS[(index // len(LAYOUTS)) % len(TAILS)])
        text = raw.decode('utf-8')
        start, end = top_level_spans(text)[TARGET]
        head = text[:start].encode('utf-8')
        tail = text[end:].encode('utf-8')
        value = _value()
        new_raw = splice_raw_bytes(raw, TARGET, value)

        expected = copy.deepcopy(base)
        expected[TARGET] = copy.deepcopy(value)
        assert json.loads(new_raw.decode('utf-8')) == expected
        # 目标区间之外逐字节相同：前缀原样、尾段原样，且只有中间那段值变了。
        assert new_raw[:len(head)] == head
        assert new_raw[len(new_raw) - len(tail):] == tail
        assert len(new_raw) != len(raw) or new_raw != raw
        for name in KEPT:
            assert raw_section_slice(new_raw, name) == raw_section_slice(raw, name)
        stable += 1

        again = splice_raw_bytes(new_raw, TARGET, value)
        assert again == new_raw
        idempotent += 1
    print(f'FUZZ CASES={CASES} STABLE={stable} IDEMPOTENT={idempotent}')


def test_splice_verification_failure_is_fail_closed(db, client, draft_factory, monkeypatch):
    '''自检失败必须 500 且不新增草稿；事务回滚，原稿不动。'''
    from sqlalchemy import func, select

    from app.models import OpsEventPlanDraft
    from app.ops import service
    from app.ops.splice import SpliceVerificationFailed

    draft = draft_factory(status='pending_review')
    before_count = db.scalar(select(func.count()).select_from(OpsEventPlanDraft))
    before_content = copy.deepcopy(draft.content)

    def boom(raw, section, section_value):
        raise SpliceVerificationFailed('TEST_FORCED', 'forced failure')

    monkeypatch.setattr(service, 'splice_raw_text', boom)
    resp = client.post(draft_path(draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
    assert resp.status_code == 500, resp.text
    assert resp.json()['code'] == 'SPLICE_VERIFICATION_FAILED'
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == before_count
    assert db.get(OpsEventPlanDraft, draft.id).content == before_content


SECTION_KEYS = tuple(SECTIONS)
FUZZ_DOCS = 50
TRICKY_STRINGS = (
    '纯中文议程与物料',
    '含双引号 " 的文本',
    '反斜杠 \\ 与转义序列 \\n\\t',
    '字面量 \\u4e2d 不是转义',
    'emoji 😀🎉',
    '括号 {}[] 与冒号: 逗号,',
    '\x01 控制字符',
    '',
)


def _random_scalar(rng: random.Random):
    roll = rng.random()
    if roll < 0.45:
        return rng.choice(TRICKY_STRINGS)
    if roll < 0.65:
        return rng.choice([0, -1, 3, 3.5, 1e6])
    if roll < 0.8:
        return rng.choice([True, False])
    return None


def _random_value(rng: random.Random, depth: int = 0):
    '''随机嵌套值：数组套对象、空对象/空数组、字符串含引号/反斜杠/中文/\\u 字面量。'''
    if depth >= 4 or rng.random() < 0.35:
        return _random_scalar(rng)
    if rng.random() < 0.5:
        if rng.random() < 0.3:
            return {}
        return {rng.choice(('k', '层', 'x1', 'a b')): _random_value(rng, depth + 1) for _ in range(rng.randint(1, 3))}
    if rng.random() < 0.2:
        return []
    return [_random_value(rng, depth + 1) for _ in range(rng.randint(1, 3))]


def test_nested_document_prefix_suffix_fuzz_50_docs(capsys) -> None:
    '''r46 fuzz：50 份随机嵌套文档 × 5 章节 = 250 个切片，验证切片语义与区间外字节恒等。

    每份文档先用 json.dumps(ensure_ascii=False) 渲染，因此 raw_section_slice 的字节
    必须与「对解析后的该键再 json.dumps(ensure_ascii=False)」逐字节相同；
    再做一次随机章节拼接，断言目标区间前缀/后缀逐字节不变、其余章节切片不变。
    '''
    rng = random.Random(20261211)
    slices = 0
    for doc_index in range(FUZZ_DOCS):
        document = {name: _random_value(rng) for name in SECTION_KEYS}
        if doc_index % 3 == 0:
            # 未知顶层键也在「目标区间之外」，前缀/后缀判据同样必须保它不变。
            document['meta'] = _random_value(rng)
        raw = json.dumps(document, ensure_ascii=False).encode('utf-8')
        for name in SECTION_KEYS:
            sliced = raw_section_slice(raw, name)
            expected = json.dumps(document[name], ensure_ascii=False).encode('utf-8')
            assert sliced == expected, (doc_index, name, sliced[:80], expected[:80])
            assert json.loads(sliced.decode('utf-8')) == document[name], (doc_index, name)
            slices += 1

        target = SECTION_KEYS[doc_index % len(SECTION_KEYS)]
        new_value = _random_value(rng)
        text = raw.decode('utf-8')
        source_start, source_end = top_level_spans(text)[target]
        new_raw = splice_raw_bytes(raw, target, new_value)
        new_text = new_raw.decode('utf-8')
        new_start, new_end = top_level_spans(new_text)[target]
        assert new_text[:new_start] == text[:source_start], (doc_index, target, 'prefix')
        assert new_text[new_end:] == text[source_end:], (doc_index, target, 'suffix')
        for other in SECTION_KEYS:
            if other != target:
                assert raw_section_slice(new_raw, other) == raw_section_slice(raw, other), (doc_index, other)
        expected_doc = copy.deepcopy(document)
        expected_doc[target] = new_value
        assert json.loads(new_text) == expected_doc, (doc_index, target)
    assert (FUZZ_DOCS, slices) == (50, 250), (FUZZ_DOCS, slices)
    print(f'FUZZ docs={FUZZ_DOCS} slices={slices} PASS')
