'''离线确定性自检：进程内 FastAPI TestClient + 内存 SQLite + 网关桩，零外部服务。

用法：python scripts/verify_offline.py
覆盖：
 ① 5 类合法但非规范的排版做章节区间替换：目标章节变了，其余 4 章节字节与源稿逐字节相同；
 ② 三类畸形源稿固定映射为 400：根非对象 / 缺章节 / 尾随内容（另含语法错误与重复顶层键）；
 ③ 孤代理字符（无法编码为 UTF-8）→ 400 INVALID_SOURCE_DOCUMENT；
 ④ 5 类接口端到端断言（TestClient + 进程内网关桩，不连数据库/模型/复核队列）：
    非法 section → 422 UNKNOWN_SECTION；已生效草稿 → 409；正常重写 → 202 且其余 4
    章节字节 sha256 与源稿相等；instruction 超 200 字 → 422 INSTRUCTION_TOO_LONG；
    配额见底 → 429 QUOTA_EXCEEDED 且草稿/任务/outbox/配额行零增量。
 ⑤ 标准库区间定位 vs tests/reference_json_spans.py 旧实现的差分对照：5 类排版 + 含未知顶层键
    的文档，逐键区间完全一致、切片可回读。
退出码：全部通过 0，任一失败 1；末行打印 RESULT: PASS cases=<n>。
'''
from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from sqlalchemy import func, select

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 下面几个环境变量必须在导入 app.* 之前设定：create_app 用内存 SQLite、进程内网关桩与
# 复核队列桩；脚本不读取也不要求任何 secret，操作人密钥由 create_app 显式注入。
os.environ['DATABASE_URL'] = 'sqlite://'
os.environ['MODEL_GATEWAY_MODE'] = 'stub'
os.environ['REVIEW_QUEUE_MODE'] = 'stub'
os.environ.setdefault('DEFAULT_ORG_ID', 'org-demo')
os.environ.setdefault('DEFAULT_SITE_ID', 'site-demo')
os.environ.setdefault('DEFAULT_STAFF_ID', 'staff-demo')

from app.core.db import get_engine, get_sessionmaker  # noqa: E402
from app.core.errors import ApiError  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Base, ModelCallQuota, OpsEventPlanDraft, OpsJob, ReviewOutbox  # noqa: E402
from app.ops.canonical import canonical_text  # noqa: E402
from app.ops.event_plan_schema import SECTIONS  # noqa: E402
from app.ops.json_spans import top_level_spans  # noqa: E402
from app.ops.source_gate import gate_source_text  # noqa: E402
from app.ops.splice import raw_section_slice, splice_raw_text  # noqa: E402
from app.seed import seed_operators  # noqa: E402
from tests.fixtures import OPERATOR_SECRETS, ORG_ID, SITE_ID, STAFF_ID  # noqa: E402
from tests.reference_json_spans import top_level_spans_reference  # noqa: E402
from tests.signing import AuthedClient  # noqa: E402

TARGET = 'agenda'
OTHERS = [name for name in SECTIONS if name != TARGET]
NEW_AGENDA = [
    {
        'start': '09:30',
        'end': '10:00',
        'title': '离线自检重写稿',
        'purpose': '验证区间替换',
        'format': '开场',
        'owner_role': '主持人',
    },
    {
        'start': '10:00',
        'end': '11:00',
        'title': '会员权益讲解',
        'purpose': '讲清权益结构',
        'format': '主题分享',
        'owner_role': '内容策划',
    },
    {
        'start': '11:00',
        'end': '12:00',
        'title': '到店转化复盘',
        'purpose': '复盘转化路径',
        'format': '圆桌讨论',
        'owner_role': '运营经理',
    },
]
CASES = 0


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _base() -> dict:
    return {
        'agenda': [
            {
                'start': '09:30',
                'end': '10:00',
                'title': '开场与会员日介绍',
                'purpose': '说明流程与权益',
                'format': '开场',
                'owner_role': '主持人',
            },
            {
                'start': '10:00',
                'end': '11:00',
                'title': '主题分享：会员权益设计',
                'purpose': '讲解权益结构',
                'format': '主题分享',
                'owner_role': '内容策划',
            },
            {
                'start': '11:00',
                'end': '12:00',
                'title': '圆桌讨论：到店转化经验',
                'purpose': '复盘转化路径',
                'format': '圆桌讨论',
                'owner_role': '运营经理',
            },
        ],
        'roles': [{'role': '运营经理', 'tasks': ['统筹流程'], 'due': 'T+3'}],
        'materials': [{'name': '签到物料包', 'quantity': 120, 'owner_role': '运营经理'}],
        'promotion_plan': [{'day': 'T-7', 'channel': '公众号', 'content': '预热文章。'}],
        'risks': [{'risk': '到场人数不足', 'likelihood': '中', 'mitigation': '提前一天确认。'}],
    }


def _compact() -> str:
    return json.dumps(_base(), ensure_ascii=False, separators=(',', ':'))


def _indent_four() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent=4)


def _tab_indent() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent='\t')


def _unicode_escaped() -> str:
    return json.dumps(_base(), ensure_ascii=True, indent=2)


def _crlf() -> str:
    return json.dumps(_base(), ensure_ascii=False, indent=2).replace('\n', '\r\n')


LAYOUTS = [
    ('compact', _compact),
    ('indent_four', _indent_four),
    ('tab_indent', _tab_indent),
    ('unicode_escaped', _unicode_escaped),
    ('crlf', _crlf),
]


def check_layout(label: str, builder) -> None:
    global CASES
    source = builder()
    before = source.encode('utf-8')
    after = splice_raw_text(before, TARGET, NEW_AGENDA).encode('utf-8')
    target_before = raw_section_slice(before, TARGET)
    target_after = raw_section_slice(after, TARGET)
    assert target_before != target_after, label + ': 目标章节未变化'
    hashes = []
    for name in OTHERS:
        old_slice = raw_section_slice(before, name)
        new_slice = raw_section_slice(after, name)
        assert old_slice == new_slice, label + ': ' + name + ' 字节变化'
        hashes.append(name + '=' + _sha(old_slice)[:16])
    parsed = json.loads(after.decode('utf-8'))
    assert parsed[TARGET] == NEW_AGENDA, label + ': 目标章节内容不符'
    assert set(parsed) == set(json.loads(source))
    CASES += 1
    print('[PASS] layout=' + label + ' target_changed=True other_sections_byte_identical=4/4 ' + ' '.join(hashes))


def check_spans_parity(label: str, text: str) -> None:
    '''标准库区间定位 vs tests/ 里的旧实现：逐键区间必须完全一致、切片可回读。'''
    global CASES
    stdlib = top_level_spans(text)
    reference = top_level_spans_reference(text)
    assert stdlib == reference, label + ': 区间与旧实现不一致'
    decoded = json.loads(text)
    for name, (start, end) in stdlib.items():
        assert text[start] not in ' \t\r\n', label + ': ' + name + ' 区间含前导空白'
        assert text[end - 1] not in ' \t\r\n', label + ': ' + name + ' 区间含尾随空白'
        assert json.loads(text[start:end]) == decoded[name], label + ': ' + name
    CASES += 1
    print('[PASS] spans_parity=' + label + ' keys=' + str(len(stdlib)) + ' identical_to_reference=True')


def check_reject(label: str, text: str, expected_code: str) -> None:
    global CASES
    try:
        gate_source_text(text)
    except ApiError as exc:
        assert exc.status_code == 400, label + ': 期望 400，实际 ' + str(exc.status_code)
        assert exc.code == expected_code, label + ': 期望 ' + expected_code + '，实际 ' + exc.code
        assert exc.detail['code'] == expected_code
        CASES += 1
        print('[PASS] malformed=' + label + ' status=400 code=' + exc.code)
        return
    raise AssertionError(label + ': 畸形源稿没有被拒绝')


def _five() -> str:
    return ', '.join('"' + name + '": []' for name in SECTIONS)


def _seed_draft(session, *, status: str = 'pending_review') -> OpsEventPlanDraft:
    content = json.loads(json.dumps(_base(), ensure_ascii=False))
    job = OpsJob(
        org_id=ORG_ID,
        site_id=SITE_ID,
        created_by=STAFF_ID,
        staff_id=STAFF_ID,
        feature_code='ops.event_plan',
        status='pending_review',
    )
    session.add(job)
    session.flush()
    draft = OpsEventPlanDraft(
        org_id=ORG_ID,
        site_id=SITE_ID,
        created_by=STAFF_ID,
        job_id=job.id,
        parent_job_id=None,
        status=status,
        title='离线自检活动方案',
        content=content,
        content_text=canonical_text(content),
        instruction='',
        regenerated_sections=[],
        section_versions={},
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    return draft


def _draft_path(draft_id, section: str) -> str:
    return '/api/ops/event-plans/' + str(draft_id) + '/sections/' + section + '/regenerate'


def check_end_to_end() -> None:
    '''4 类接口端到端断言：真 TestClient 走路由/鉴权/事务，模型与复核队列全部是进程内桩。'''
    global CASES
    # 先建 app 再取库：database_url 来自 app.state.settings（内存 SQLite），
    # 与请求内 get_session 用的是同一个 engine，且不需要任何 secret 环境变量。
    app = create_app(OPERATOR_SECRETS)
    database_url = app.state.settings.database_url
    engine = get_engine(database_url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(database_url)
    with factory() as session:
        seed_operators(session)
        invalid_section_draft = _seed_draft(session)
        effective_draft = _seed_draft(session, status='effective')
        source_draft = _seed_draft(session)
        source_text = source_draft.content_text
    with AuthedClient(app) as client:
        gateway = app.state.model_gateway
        # ① 非法 section：框架层白名单校验 → 422 UNKNOWN_SECTION，模型一次都没调。
        resp = client.post(_draft_path(invalid_section_draft.id, 'budget'), json={'instruction': '非法章节'})
        assert resp.status_code == 422, resp.text
        body = resp.json()
        assert body['code'] == 'UNKNOWN_SECTION', body
        assert body['allowed'] == list(SECTIONS), body
        assert gateway.call_count == 0, gateway.call_count
        CASES += 1
        print('[PASS] e2e=unknown_section status=422 code=UNKNOWN_SECTION model_calls=0')
        # ② 已生效草稿：状态门禁 409，不扣配额、不调模型。
        resp = client.post(_draft_path(effective_draft.id, 'agenda'), json={'instruction': '已生效草稿重写'})
        assert resp.status_code == 409, resp.text
        body = resp.json()
        assert body['code'] == 'DRAFT_NOT_PENDING_REVIEW', body
        assert body['detail']['current_status'] == 'effective', body
        assert gateway.call_count == 0, gateway.call_count
        CASES += 1
        print('[PASS] e2e=effective_draft status=409 code=DRAFT_NOT_PENDING_REVIEW model_calls=0')
        # ③ 正常重写：202，其余 4 章节的字节 sha256 与源稿完全相同，目标章节确实变了。
        resp = client.post(_draft_path(source_draft.id, 'agenda'), json={'instruction': '议程压缩到 2 小时'})
        assert resp.status_code == 202, resp.text
        body = resp.json()
        with factory() as session:
            child = session.get(OpsEventPlanDraft, uuid.UUID(body['draft_id']))
            assert child is not None and isinstance(child.content_text, str)
            child_text = child.content_text
        before = source_text.encode('utf-8')
        after = child_text.encode('utf-8')
        assert raw_section_slice(before, TARGET) != raw_section_slice(after, TARGET)
        kept = 0
        for name in OTHERS:
            source_sha = _sha(raw_section_slice(before, name))
            assert source_sha == _sha(raw_section_slice(after, name)), name
            assert body['section_byte_hashes'][name] == source_sha, name
            kept += 1
        assert kept == 4, kept
        assert gateway.call_count == 1, gateway.call_count
        CASES += 1
        print('[PASS] e2e=normal_rewrite status=202 other_sections_sha256_equal=4/4 target_changed=True')
        # ④ instruction 超 200 字：422 INSTRUCTION_TOO_LONG，且没有新的模型调用。
        resp = client.post(_draft_path(source_draft.id, 'agenda'), json={'instruction': '议' * 201})
        assert resp.status_code == 422, resp.text
        body = resp.json()
        assert body['code'] == 'INSTRUCTION_TOO_LONG', body
        assert gateway.call_count == 1, gateway.call_count
        CASES += 1
        print('[PASS] e2e=instruction_too_long status=422 code=INSTRUCTION_TOO_LONG model_calls_unchanged=True')
        # ⑤ 配额见底：只读预检在取锁之前直接 429，草稿/任务/outbox/配额行一个都不新增，模型不再被调用。
        with factory() as session:
            drafts_before = session.scalar(select(func.count()).select_from(OpsEventPlanDraft))
            jobs_before = session.scalar(select(func.count()).select_from(OpsJob))
            outbox_before = session.scalar(select(func.count()).select_from(ReviewOutbox))
            quota_before = session.scalar(select(func.count()).select_from(ModelCallQuota))
        original_settings = app.state.settings
        app.state.settings = replace(original_settings, daily_limit=0)
        try:
            resp = client.post(_draft_path(source_draft.id, 'agenda'), json={'instruction': '配额已满'})
        finally:
            app.state.settings = original_settings
        assert resp.status_code == 429, resp.text
        body = resp.json()
        assert body['code'] == 'QUOTA_EXCEEDED', body
        assert body['detail']['limit'] == 0, body
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(OpsEventPlanDraft)) == drafts_before
            assert session.scalar(select(func.count()).select_from(OpsJob)) == jobs_before
            assert session.scalar(select(func.count()).select_from(ReviewOutbox)) == outbox_before
            assert session.scalar(select(func.count()).select_from(ModelCallQuota)) == quota_before
        assert gateway.call_count == 1, gateway.call_count
        CASES += 1
        print('[PASS] e2e=quota_precheck status=429 code=QUOTA_EXCEEDED new_rows=0 model_calls_unchanged=True')


def main() -> int:
    for label, builder in LAYOUTS:
        check_layout(label, builder)
    for label, builder in LAYOUTS:
        check_spans_parity(label, builder())
    unknown = dict(_base())
    unknown['notes'] = ['额外顶层键', {'a': 1}]
    unknown['meta'] = {'generated_by': 'verify_offline', 'rev': 3}
    check_spans_parity('unknown_top_level_keys', json.dumps(unknown, ensure_ascii=False, indent=2))
    check_reject('root_not_object', '[{' + _five() + '}]', 'INVALID_SOURCE_DOCUMENT')
    check_reject('trailing_comma', '{' + _five() + ',}', 'INVALID_SOURCE_DOCUMENT')
    check_reject('missing_section', '{"agenda": [], "roles": []}', 'UNPARSEABLE_SOURCE_DOCUMENT')
    check_reject('trailing_data', '{' + _five() + '} tail', 'UNPARSEABLE_SOURCE_DOCUMENT')
    check_reject('duplicate_top_level_key', '{' + _five() + ', "agenda": []}', 'DUPLICATE_TOP_LEVEL_KEY')
    check_reject('duplicate_top_level_key_again', '{' + _five() + ', "risks": []}', 'DUPLICATE_TOP_LEVEL_KEY')
    check_reject('lone_surrogate', '{"agenda": "\ud800"}', 'INVALID_SOURCE_DOCUMENT')
    check_end_to_end()
    print('RESULT: PASS cases=' + str(CASES))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
