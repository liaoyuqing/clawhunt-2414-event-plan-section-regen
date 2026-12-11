'''离线确定性演示：进程内 TestClient + 内存 SQLite + 固定 stub 网关，不联网、不起服务。

用法：  python -m app.demo
输出（固定 5 行）：
  AC1 other_sections_byte_identical=True
  AC2 effective_draft=409
  AC3 unknown_section=422
  AC4 original_unchanged=True
  DEMO operator_id=ops_demo secret_sha256=<该演示密钥的完整 64 位十六进制 sha256>
'''
from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import time
from typing import Any

OPERATOR_ID = 'ops_demo'
DEMO_OPERATOR_IDS = ('ops_demo', 'ops_lead', 'ops_retired')

DEMO_CONTENT: dict[str, Any] = {
    'title': '虚构活动方案',
    'goal': '演示分节重写：只替换目标章节，其余章节原样拷贝。',
    'agenda': [
        {'start': '09:30', 'end': '10:00', 'title': '开场', 'format': '开场', 'owner_role': '主持人'},
        {'start': '10:00', 'end': '11:00', 'title': '主题分享', 'format': '主题分享', 'owner_role': '内容策划'},
        {'start': '11:00', 'end': '12:00', 'title': '圆桌讨论', 'format': '圆桌讨论', 'owner_role': '运营经理'},
    ],
    'roles': [{'role': '运营经理', 'tasks': ['统筹流程'], 'due': 'T+3'}],
    'materials': [{'name': '签到物料包', 'quantity': 10, 'owner_role': '运营经理'}],
    'promotion_plan': [{'day': 'T-7', 'channel': '公众号', 'content': '预热文章'}],
    'risks': [
        {'risk': '人数不足', 'likelihood': '中', 'mitigation': '提前确认' },
        {'risk': '设备故障', 'likelihood': '低', 'mitigation': '备用设备' },
        {'risk': '环节超时', 'likelihood': '中', 'mitigation': '计时卡' },
    ],
}


def _boom(message: str) -> None:
    raise SystemExit('DEMO FAILED: ' + message)


def _operator_secrets() -> dict[str, str]:
    '''环境有 APP_OPERATOR_SECRETS 就用它；没有就现场生成，绝不写入环境或磁盘。'''
    raw = os.environ.get('APP_OPERATOR_SECRETS', '').strip()
    if not raw:
        return {operator_id: secrets.token_hex(32) for operator_id in DEMO_OPERATOR_IDS}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit('DEMO FAILED: APP_OPERATOR_SECRETS 不是合法 JSON') from exc
    if not isinstance(parsed, dict) or not parsed:
        raise SystemExit('DEMO FAILED: APP_OPERATOR_SECRETS 必须是非空 JSON 对象')
    return {str(key): str(value) for key, value in parsed.items()}


def main() -> int:
    os.environ['DATABASE_URL'] = 'sqlite://'
    os.environ['OPS_DAILY_LIMIT'] = '20'
    os.environ['MODEL_GATEWAY_MODE'] = 'stub'
    os.environ['REVIEW_QUEUE_MODE'] = 'stub'
    # 不写任何 secret 环境变量：没有环境配置时密钥每次运行现场生成，只存在进程内存。
    operator_secrets = _operator_secrets()

    from fastapi.testclient import TestClient

    from app.api.deps import sign_request
    from app.core.db import get_engine, get_sessionmaker
    from app.main import create_app
    from app.models import Base, OpsEventPlanDraft, OpsJob
    from app.seed import seed_operators
    from app.ops.canonical import canonical_bytes, canonical_text

    engine = get_engine('sqlite://')
    Base.metadata.create_all(engine)
    factory = get_sessionmaker('sqlite://')
    with factory() as seed_session:
        seed_operators(seed_session)

    def make_draft(status: str = 'pending_review') -> str:
        with factory() as session:
            job = OpsJob(org_id='org-demo', site_id='site-demo', created_by='staff-demo', staff_id='staff-demo',
                         feature_code='ops.event_plan', status=status)
            session.add(job)
            session.flush()
            draft = OpsEventPlanDraft(org_id='org-demo', site_id='site-demo', created_by='staff-demo',
                                      job_id=job.id, parent_job_id=None, status=status,
                                      title=DEMO_CONTENT['title'], content=copy.deepcopy(DEMO_CONTENT),
                                      content_text=canonical_text(DEMO_CONTENT),
                                      regenerated_sections=[], section_versions={})
            session.add(draft)
            session.commit()
            return draft.id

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
        path = '/api/ops/event-plans/' + str(draft_id) + '/sections/' + section + '/regenerate'
        body = json.dumps({'instruction': instruction}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return client.post(path, content=body, headers=headers('POST', path, body))

    app = create_app(operator_secrets=operator_secrets)
    with TestClient(app) as client:
        original_id = make_draft()
        response = post(client, original_id, 'agenda', '议程压缩到 2 小时')
        if response.status_code != 202:
            _boom('AC1 status=' + str(response.status_code) + ' body=' + response.text[:200])
        new_content = response.json()['content']
        same = all(
            canonical_bytes(new_content.get(name)) == canonical_bytes(DEMO_CONTENT.get(name))
            for name in ('roles', 'materials', 'promotion_plan', 'risks')
        )
        if not same:
            _boom('AC1 other sections changed')
        print('AC1 other_sections_byte_identical=True')

        approved_id = make_draft('approved')
        response = post(client, approved_id, 'agenda', '已生效草稿再重写')
        if response.status_code != 409:
            _boom('AC2 status=' + str(response.status_code))
        print('AC2 effective_draft=409')

        response = post(client, original_id, 'unknown', '不存在的章节')
        if response.status_code != 422:
            _boom('AC3 status=' + str(response.status_code))
        print('AC3 unknown_section=422')

        with factory() as session:
            stored = session.get(OpsEventPlanDraft, original_id)
            unchanged = stored is not None and stored.status == 'pending_review' and canonical_bytes(stored.content) == canonical_bytes(DEMO_CONTENT)
        if not unchanged:
            _boom('AC4 original draft changed')
        print('AC4 original_unchanged=True')
        # 完整 64 位十六进制：这是演示密钥的 sha256 指纹，不是密钥本身，也不是 HMAC。
        secret_sha256 = hashlib.sha256(operator_secrets[OPERATOR_ID].encode('utf-8')).hexdigest()
        print('DEMO operator_id=' + OPERATOR_ID + ' secret_sha256=' + secret_sha256)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
