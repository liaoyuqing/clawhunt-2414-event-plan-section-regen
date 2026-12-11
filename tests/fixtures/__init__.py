# 虚构测试数据：不出现任何客户真实名称或真实联系方式。
# 活动方案示例内容严格满足 schemas/ops/event_plan.v1.json。
from __future__ import annotations

from typing import Any

ORG_ID = 'org-demo'
SITE_ID = 'site-demo'
STAFF_ID = 'staff-demo'
OPERATOR_ID = 'ops_demo'
OPERATOR_HEADER = 'X-Operator-Id'
SIGNATURE_HEADER = 'X-Operator-Signature'
TIMESTAMP_HEADER = 'X-Operator-Timestamp'
# 仅用于离线测试的假密钥；真实密钥只从环境变量读，不进仓库。
# 必须是 32–128 位十六进制且各操作人不重复（config.normalize_secrets 会校验）。
OPERATOR_SECRET = '0123456789abcdef0123456789abcdef'
OPERATOR_SECRETS = {
    'ops_demo': OPERATOR_SECRET,
    'ops_lead': '11111111111111111111111111111111',
    'ops_retired': '22222222222222222222222222222222',
    'ops_former': '33333333333333333333333333333333',
}

SAMPLE_CONTENT: dict[str, Any] = {
    'title': '秋季会员日活动方案',
    'goal': '提升老会员活跃度，并为新会员提供首次到店转化路径。',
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
    'roles': [
        {
            'role': '运营经理',
            'tasks': ['统筹流程', '现场协调'],
            'due': 'T+3',
        },
        {
            'role': '内容策划',
            'tasks': ['主题材料制作'],
            'due': 'T+5',
        },
    ],
    'materials': [
        {
            'name': '签到物料包',
            'quantity': 120,
            'owner_role': '运营经理',
        },
        {
            'name': '主题展板',
            'quantity': 6,
            'owner_role': '内容策划',
        },
    ],
    'promotion_plan': [
        {
            'day': 'T-7',
            'channel': '公众号',
            'content': '会员日预热文章，公布活动亮点。',
        },
        {
            'day': 'T-1',
            'channel': '社群',
            'content': '社群提醒报名，说明席位有限。',
        },
    ],
    'risks': [
        {
            'risk': '现场到场人数不足',
            'likelihood': '中',
            'mitigation': '提前一天电话确认到场名单。',
        },
        {
            'risk': '设备临时故障',
            'likelihood': '低',
            'mitigation': '准备备用投屏设备与离线演示稿。',
        },
        {
            'risk': '分享环节超时',
            'likelihood': '中',
            'mitigation': '设置主持人计时卡，超时则压缩问答。',
        },
    ],
}

OTHER_SECTIONS = ('roles', 'materials', 'promotion_plan', 'risks')
