"""三份「像真实 LLM 输出」的原始响应，逐字保存，用于离线校验链路测试。

这些字符串不经过任何序列化改写；测试只把它们交给 parse_model_output，
再走与生产相同的越界检测 / 子 Schema 校验 / 落库逻辑。
"""
from __future__ import annotations

NORMAL_JSON = '{"agenda":[{"start":"09:30","end":"10:00","title":"签到与开场","purpose":"完成签到并介绍当天流程","format":"开场","owner_role":"主持人"},{"start":"10:00","end":"10:40","title":"会员权益解读","purpose":"讲清权益内容与使用方式","format":"主题分享","owner_role":"内容策划"},{"start":"10:40","end":"11:20","title":"圆桌讨论：到店转化","purpose":"复盘可复用的转化动作","format":"圆桌讨论","owner_role":"运营经理"}]}'

FENCED_JSON = """```json
{"agenda":[{"start":"13:30","end":"14:00","title":"下午场签到","purpose":"完成下午场签到并引导入座","format":"开场","owner_role":"运营经理"},{"start":"14:00","end":"14:40","title":"会员案例拆解","purpose":"用案例说明权益使用路径","format":"主题分享","owner_role":"内容策划"},{"start":"14:40","end":"15:20","title":"现场答疑","purpose":"集中回答会员问题","format":"闭门问答","owner_role":"主持人"}]}
```"""

OFFENDING_JSON = '{"agenda":[{"start":"15:00","end":"15:30","title":"临时加的圆桌","purpose":"讨论会员反馈","format":"圆桌讨论","owner_role":"运营经理"}],"risks":[{"risk":"模型越界输出了第二个章节","likelihood":"高","mitigation":"整份输出应被拒绝"}]}'

REAL_MODEL_RESPONSES = (NORMAL_JSON, FENCED_JSON, OFFENDING_JSON)