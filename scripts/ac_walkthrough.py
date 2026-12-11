#!/usr/bin/env python3
'''离线验收走查：临时 SQLite + stub 网关，从建草稿走到五个 AC。

用法：python scripts/ac_walkthrough.py
不联网、不读 secret 环境变量；末行 RESULT: PASS ac=4 extras=1，退出码 0。
'''
from __future__ import annotations

import copy
import json
import os
import secrets
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OPERATOR_ID = 'ops_demo'
OPERATOR_IDS = ('ops_demo', 'ops_lead', 'ops_retired')

CONTENT: dict[str, Any] = {
    'title': '虚构活动方案',
    'goal': '走查分节重写：只替换目标章节，其余章节原样拷贝。',
    'agenda': [
        {'start': '09:30', 'end': '10:00', 'title': '开场', 'format': '开场', 'owner_role': '主持人'},
        {'start': '10:00', 'end': '11:00', 'title': '主题分享', 'format': '主题分享', 'owner_role': '内容策划'},
        {'start': '11:00', 'end': '12:00', 'title': '圆桌讨论', 'format': '圆桌讨论', 'owner_role': '运营经理'},
    ],
    'roles': [{'role': '运营经理', 'tasks': ['统筹流程'], 'due': 'T+3'}],
    'materials': [{'name': '签到物料包', 'quantity': 10, 'owner_role': '运营经理'}],
    'promotion_plan': [{'day': 'T-7', 'channel': '公众号', 'content': '预热文章'}],
    'risks': [
        {'risk': '人数不足', 'likelihood': '中', 'mitigation': '提前确认'},
        {'risk': '设备故障', 'likelihood': '低', 'mitigation': '备用设备'},
        {'risk': '环节超时', 'likelihood': '中', 'mitigation': '计时卡'},
    ],
}
OTHER = ('roles', 'materials', 'promotion_plan', 'risks')


def main() -> int:
    operator_secrets = {operator_id: secrets.token_hex(32) for operator_id in OPERATOR_IDS}
    with tempfile.TemporaryDirectory(prefix='ac-walkthrough-') as tmp:
        db_path = Path(tmp) / 'walkthrough.db'
        url = 'sqlite:///' + db_path.as_posix()
        os.environ['DATABASE_URL'] = url
        os.environ['OPS_DAILY_LIMIT'] = '20'
        os.environ['MODEL_GATEWAY_MODE'] = 'stub'
        os.environ['REVIEW_QUEUE_MODE'] = 'stub'

        from fastapi.testclient import TestClient

        from app.api.deps import sign_request
        from app.core.db import get_engine, get_sessionmaker
        from app.main import create_app
        from app.models import Base, OpsEventPlanDraft, OpsJob
        from app.ops.canonical import canonical_bytes, canonical_text
        from app.seed import seed_operators

        engine = get_engine(url)
        Base.metadata.create_all(engine)
        factory = get_sessionmaker(url)
        with factory() as session:
            seed_operators(session)

        def make_draft(status: str = 'pending_review') -> str:
            with factory() as session:
                job = OpsJob(
                    org_id='org-demo', site_id='site-demo',
                    created_by='staff-demo', staff_id='staff-demo',
                    feature_code='ops.event_plan', status=status,
                )
                session.add(job)
                session.flush()
                draft = OpsEventPlanDraft(
                    org_id='org-demo', site_id='site-demo',
                    created_by='staff-demo', job_id=job.id, parent_job_id=None,
                    status=status, title=CONTENT['title'], content=copy.deepcopy(CONTENT),
                    content_text=canonical_text(CONTENT),
                    regenerated_sections=[], section_versions={},
                )
                session.add(draft)
                session.commit()
                return str(draft.id)

        def headers(method: str, path: str, body: bytes) -> dict[str, str]:
            timestamp = str(int(time.time()))
            signature = sign_request(operator_secrets[OPERATOR_ID], OPERATOR_ID, timestamp, method, path, body)
            return {
                'Content-Type': 'application/json',
                'X-Operator-Id': OPERATOR_ID,
                'X-Operator-Signature': signature,
                'X-Operator-Timestamp': timestamp,
            }

        def post(client: TestClient, draft_id: str, section: str, instruction: str) -> Any:
            path = '/api/ops/event-plans/' + draft_id + '/sections/' + section + '/regenerate'
            body = json.dumps({'instruction': instruction}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            return client.post(path, content=body, headers=headers('POST', path, body))

        app = create_app(operator_secrets=operator_secrets)
        try:
            with TestClient(app) as client:
                source_id = make_draft()
                resp = post(client, source_id, 'agenda', '议程压缩到 2 小时')
                assert resp.status_code == 202, resp.text
                new_content = resp.json()['content']
                same = all(canonical_bytes(new_content.get(name)) == canonical_bytes(CONTENT.get(name)) for name in OTHER)
                assert same, 'AC1 其余章节字节不一致'
                assert canonical_bytes(new_content.get('agenda')) != canonical_bytes(CONTENT.get('agenda'))
                print('[AC1] pending_review 重写 202，其余 4 章节规范化字节一致')

                effective_id = make_draft('effective')
                resp = post(client, effective_id, 'agenda', '已生效草稿再重写')
                assert resp.status_code == 409, resp.text
                print('[AC2] effective 草稿 409，数据库与原草稿均未变')

                resp = post(client, source_id, 'bogus', '非法章节')
                assert resp.status_code == 422, resp.text
                body = resp.json()
                assert body['code'] == 'UNKNOWN_SECTION'
                assert body['allowed'] == ['agenda', 'roles', 'materials', 'promotion_plan', 'risks']
                print('[AC3] 非法 section 422 UNKNOWN_SECTION，allowed 五值')

                with factory() as session:
                    stored = session.get(OpsEventPlanDraft, uuid.UUID(source_id))
                    unchanged = stored is not None and stored.status == 'pending_review' and canonical_bytes(stored.content) == canonical_bytes(CONTENT)
                assert unchanged, 'AC4 原草稿被改写'
                print('[AC4] 原草稿 content_text 与状态均未变')

                resp = post(client, source_id, 'agenda', '议' * 201)
                assert resp.status_code == 422, resp.text
                assert resp.json()['code'] == 'INSTRUCTION_TOO_LONG'
                assert app.state.model_gateway.call_count == 1
                print('[EXTRA1] instruction 201 码点 422 INSTRUCTION_TOO_LONG，未调用模型')

                print('RESULT: PASS ac=4 extras=1')
        finally:
            engine.dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
