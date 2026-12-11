'''可执行自证：五章节草稿走分节重写纯函数路径，只改目标章节，其余四章节字节不变。

python scripts/canonical_demo.py 直接跑，离线、不连库、不调真实网关。
末行固定打印 RESULT: PASS sections=4 unchanged=4 idempotent=1。
'''
from __future__ import annotations

import hashlib
import json
import sys
import uuid
from pathlib import Path

# 直接 python scripts/canonical_demo.py 时把仓库根加入导入路径
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.clients.model_gateway import StubModelGateway  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import build_engine  # noqa: E402
from app.models import Base  # noqa: E402
from app.models.ops_event_plan_draft import OpsEventPlanDraft  # noqa: E402
from app.models.ops_job import OpsJob  # noqa: E402
from app.ops.canonical import (  # noqa: E402
    assert_canonical,
    canonical_section_bytes,
    canonical_text,
)
from app.ops.event_plan_schema import SECTIONS  # noqa: E402
from app.ops.service import regenerate_section  # noqa: E402

ORG_ID = 'org-demo'
SITE_ID = 'site-demo'
STAFF_ID = 'staff-demo'
OPERATOR_ID = 'ops_demo'
# 仅用于离线演示的假密钥，真实密钥只从环境变量读。
DEMO_SECRET = '0123456789abcdef0123456789abcdef'
TARGET_SECTION = 'agenda'

DEMO_CONTENT: dict[str, object] = {
    'title': '秋季会员日活动方案',
    'goal': '提升老会员活跃度，并为新会员提供首次到店转化路径。',
    'agenda': [
        {'start': '09:30', 'end': '10:00', 'title': '开场与会员日介绍', 'purpose': '说明流程与权益', 'format': '开场', 'owner_role': '主持人'},
        {'start': '10:00', 'end': '11:00', 'title': '主题分享：会员权益设计', 'purpose': '讲解权益结构', 'format': '主题分享', 'owner_role': '内容策划'},
        {'start': '11:00', 'end': '12:00', 'title': '圆桌讨论：到店转化经验', 'purpose': '复盘转化路径', 'format': '圆桌讨论', 'owner_role': '运营经理'},
    ],
    'roles': [
        {'role': '运营经理', 'tasks': ['统筹流程', '现场协调'], 'due': 'T+3'},
        {'role': '内容策划', 'tasks': ['主题材料制作'], 'due': 'T+5'},
    ],
    'materials': [
        {'name': '签到物料包', 'quantity': 120, 'owner_role': '运营经理'},
        {'name': '主题展板', 'quantity': 6, 'owner_role': '内容策划'},
    ],
    'promotion_plan': [
        {'day': 'T-7', 'channel': '公众号', 'content': '会员日预热文章，公布活动亮点。'},
        {'day': 'T-1', 'channel': '社群', 'content': '社群提醒报名，说明席位有限。'},
    ],
    'risks': [
        {'risk': '现场到场人数不足', 'likelihood': '中', 'mitigation': '提前一天电话确认到场名单。'},
        {'risk': '设备临时故障', 'likelihood': '低', 'mitigation': '准备备用投屏设备与离线演示稿。'},
        {'risk': '分享环节超时', 'likelihood': '中', 'mitigation': '设置主持人计时卡，超时则压缩问答。'},
    ],
}


def _factory() -> sessionmaker[Session]:
    engine = build_engine('sqlite://')
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def seed_draft(session: Session, content_text: str) -> OpsEventPlanDraft:
    job = OpsJob(
        org_id=ORG_ID, site_id=SITE_ID, created_by=STAFF_ID, staff_id=STAFF_ID,
        feature_code='ops.event_plan', status='pending_review',
    )
    session.add(job)
    session.flush()
    draft = OpsEventPlanDraft(
        org_id=ORG_ID, site_id=SITE_ID, created_by=STAFF_ID, job_id=job.id,
        status='pending_review', title='五章节演示稿',
        content=json.loads(content_text), content_text=content_text,
        regenerated_sections=[], section_versions={},
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    return draft


def _regenerate(session: Session, settings, draft: OpsEventPlanDraft) -> str:
    result = regenerate_section(
        session=session, draft_id=draft.id, section=TARGET_SECTION,
        instruction='议程压缩到 2 小时', gateway=StubModelGateway(),
        staff_id=OPERATOR_ID, org_id=ORG_ID, site_id=SITE_ID, settings=settings,
    )
    child = session.get(OpsEventPlanDraft, uuid.UUID(result.draft_id))
    assert child is not None
    return assert_canonical(child.content_text)


def main() -> int:
    settings = get_settings({'ops_demo': DEMO_SECRET})
    source_text = canonical_text(DEMO_CONTENT)
    before = json.loads(source_text)
    factory = _factory()
    session = factory()
    try:
        first = _regenerate(session, settings, seed_draft(session, source_text))
        second = _regenerate(session, settings, seed_draft(session, source_text))
    finally:
        session.close()
    after = json.loads(first)
    unchanged = [
        name for name in SECTIONS
        if name != TARGET_SECTION
        and canonical_section_bytes(before, name) == canonical_section_bytes(after, name)
    ]
    for name in SECTIONS:
        if name == TARGET_SECTION:
            continue
        print(name + ' UNCHANGED=' + str(name in unchanged))
    # 整份新稿也必须等于「只替换目标章节后的对象」的规范化字节。
    expected = dict(before)
    expected[TARGET_SECTION] = after[TARGET_SECTION]
    recomposed = first == canonical_text(expected) and first == canonical_text(json.loads(first))
    idempotent = second == first
    print('SRC_SHA=' + hashlib.sha256(source_text.encode('utf-8')).hexdigest())
    print('NEW_SHA=' + hashlib.sha256(first.encode('utf-8')).hexdigest())
    print('RECOMPOSED=' + str(recomposed) + ' IDEMPOTENT=' + str(idempotent))
    passed = len(unchanged) == 4 and recomposed and idempotent
    print(
        'RESULT: ' + ('PASS' if passed else 'FAIL')
        + ' sections=4 unchanged=' + str(len(unchanged))
        + ' idempotent=' + str(int(idempotent))
    )
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
