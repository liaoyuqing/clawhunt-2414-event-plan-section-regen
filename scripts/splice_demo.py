'''离线拼接自检 demo：6 份内存文档 × 5 个章节 = 30 次「切片 + 拼接 + 自检」。

用法：python scripts/splice_demo.py

约束（与交付声明一致）：
- 脚本自身只 import 标准库与 app.ops.splice；不建数据库、不起 HTTP、不读写工件，
  6 份文档全部在内存里构造与销毁（导入链里的 jsonschema 是工程既有依赖，不是本脚本的依赖）；
- 6 份文档覆盖：普通 / 嵌套对象数组 / `\\uXXXX` 中文转义 / 未知顶层键 / indent=4 / CRLF 行尾；
- 每份文档对 5 个章节各做一次拼接，每次断言四件事，判据直接调用被测实现的公开函数：
  ① assert_outside_target_identical：目标区间之外的前缀与后缀逐字节不变；
  ② compare_unchanged_sections：其余 4 个章节的原始字节切片逐字节不变；
  ③ json.loads(新稿) == 「原对象深拷贝 + 只替换目标键」；
  ④ 同值二次拼接所得字节与第一次完全相同（幂等）。
- 另演一遍失败路径：把新稿前缀改 1 个字节，必须抛
  SpliceVerificationFailed('SPLICE_OUTSIDE_TARGET_CHANGED')，消息带 before/after sha256 前 16 位；
- 末行固定打印 RESULT 行；全部通过退出码 0，任一断言失败抛 AssertionError 退出 1。
'''
from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 只导入被测模块：必要符号都从它的命名空间取（SECTIONS / top_level_spans 等由它再导出），
# 因此本脚本不把数据库、HTTP 客户端、应用工厂拉进进程。
from app.ops import splice as splice_ops  # noqa: E402

SECTIONS: tuple[str, ...] = tuple(splice_ops.SECTIONS)


def new_value(section: str, label: str) -> object:
    '''为某个章节造一份新的值：内容与源稿不同，且带 label 便于人眼核对是哪次替换。'''
    if section == 'agenda':
        return [
            {'start': '09:00', 'end': '09:30', 'title': '签到与暖场 ' + label,
             'purpose': '收集到场名单', 'format': '开场', 'owner_role': '签到组'},
            {'start': '09:30', 'end': '10:30', 'title': '主题分享 ' + label,
             'purpose': '讲清活动目标', 'format': '主题分享', 'owner_role': '内容组'},
            {'start': '10:30', 'end': '11:00', 'title': '答疑 ' + label,
             'purpose': '现场收口', 'format': '闭门问答', 'owner_role': '主持人'},
        ]
    if section == 'roles':
        return [
            {'role': '统筹 ' + label, 'tasks': ['排期确认', '物料到位'], 'due': 'T-3'},
            {'role': '现场 ' + label, 'tasks': ['引导入座', '设备调试'], 'due': 'T-1'},
        ]
    if section == 'materials':
        return [
            {'name': '易拉宝 ' + label, 'quantity': 2, 'owner_role': '物料组'},
            {'name': '伴手礼 ' + label, 'quantity': 60, 'owner_role': '采购组'},
        ]
    if section == 'promotion_plan':
        return [
            {'day': 'T-7', 'channel': '公众号', 'content': '首轮预告 ' + label},
            {'day': 'T-2', 'channel': '社群', 'content': '二次提醒 ' + label},
        ]
    if section == 'risks':
        return [
            {'risk': '到场率不足 ' + label, 'likelihood': '中', 'mitigation': '提前两天电话确认'},
            {'risk': '设备故障 ' + label, 'likelihood': '低', 'mitigation': '备用投影与转接头'},
            {'risk': '现场拥挤 ' + label, 'likelihood': '低', 'mitigation': '分流到两间教室'},
        ]
    raise KeyError(section)


def base_doc(label: str) -> dict[str, object]:
    '''七键活动方案对象：五个章节 + title/goal；键序固定，便于人眼比对前缀/后缀。'''
    return {
        'title': 'splice-demo-' + label,
        'goal': '离线演示：只替换目标章节，其余章节的原始字节不动。',
        'agenda': [
            {'start': '09:00', 'end': '09:40', 'title': '开场 ' + label,
             'purpose': '自我介绍', 'format': '开场', 'owner_role': '主持人'},
            {'start': '09:40', 'end': '10:40', 'title': '分享 ' + label,
             'purpose': '讲透方法', 'format': '主题分享', 'owner_role': '讲师'},
            {'start': '10:40', 'end': '11:20', 'title': '讨论 ' + label,
             'purpose': '答疑', 'format': '圆桌讨论', 'owner_role': '主持人'},
        ],
        'roles': [
            {'role': '统筹 ' + label, 'tasks': ['排期', '预算'], 'due': 'T-5'},
            {'role': '执行 ' + label, 'tasks': ['布置', '签到'], 'due': 'T-1'},
        ],
        'materials': [
            {'name': '海报 ' + label, 'quantity': 10, 'owner_role': '设计组'},
            {'name': '水牌 ' + label, 'quantity': 4, 'owner_role': '物料组'},
        ],
        'promotion_plan': [
            {'day': 'T-10', 'channel': '官网', 'content': '开放报名 ' + label},
            {'day': 'T-3', 'channel': '短信', 'content': '开场提醒 ' + label},
        ],
        'risks': [
            {'risk': '报名不足 ' + label, 'likelihood': '中', 'mitigation': '扩大触达渠道'},
            {'risk': '天气突变 ' + label, 'likelihood': '低', 'mitigation': '改线上直播'},
            {'risk': '讲者迟到 ' + label, 'likelihood': '低', 'mitigation': '预留机动环节'},
        ],
    }


def nested_doc() -> dict[str, object]:
    '''章节值是深层嵌套对象/数组：字符串里故意放 `{ } [ ]`、转义引号与换行制表。'''
    doc = base_doc('nested')
    doc['roles'] = [
        {
            'role': '嵌套编排',
            'tasks': ['外层数组', [{'inner': ['再一层', '含 { } 与 [ ]']}]],
            'due': 'T-2',
            'meta': {'owner': {'name': '分组', 'tags': ['a', 'b']}, 'note': '引号 \" 与反斜杠 \\' },
        },
    ]
    doc['risks'] = [
        {
            'risk': '嵌套对象里的括号不是边界',
            'likelihood': '低',
            'mitigation': {'steps': [{'k': [1, 2, {'deep': '值'}]}], 'owner': {'role': '风控'}},
        },
    ]
    return doc


def escape_doc() -> dict[str, object]:
    '''整份文档用 `\\uXXXX` 写中文（ensure_ascii=True），拼接后新值应同风格转义。'''
    doc = base_doc('escape')
    doc['agenda'] = [
        {'start': '09:00', 'end': '09:30', 'title': '签到与暖场',
         'purpose': '中文全部以转义写法存在', 'format': '开场', 'owner_role': '签到组'},
        {'start': '09:30', 'end': '10:30', 'title': '主题分享',
         'purpose': '校验转义不被切开', 'format': '主题分享', 'owner_role': '内容组'},
        {'start': '10:30', 'end': '11:00', 'title': '答疑',
         'purpose': '现场收口', 'format': '闭门问答', 'owner_role': '主持人'},
    ]
    return doc


def unknown_key_doc() -> dict[str, object]:
    '''未知顶层键夹在已知章节之间与文档末尾：前缀/后缀判据必须覆盖它们。'''
    doc = base_doc('unknown')
    return {
        'title': doc['title'],
        'schema_version': 3,
        'goal': doc['goal'],
        'agenda': doc['agenda'],
        'meta': {'source': 'in-memory demo', 'flags': ['x', 'y']},
        'roles': doc['roles'],
        'materials': doc['materials'],
        'x_experiment': [1, 2, 3],
        'promotion_plan': doc['promotion_plan'],
        'risks': doc['risks'],
        'tail_note': '文档末尾的未知键也必须逐字节保留',
    }


def build_documents() -> list[tuple[str, str]]:
    '''6 份内存文档的 (label, 文本)；文本是唯一输入，函数不碰磁盘。'''
    plain = json.dumps(base_doc('plain'), ensure_ascii=False, indent=2)
    nested = json.dumps(nested_doc(), ensure_ascii=False, indent=2)
    escaped = json.dumps(escape_doc(), ensure_ascii=True, indent=2)
    unknown = json.dumps(unknown_key_doc(), ensure_ascii=False, indent=2)
    indent4 = json.dumps(base_doc('indent4'), ensure_ascii=False, indent=4)
    crlf = json.dumps(base_doc('crlf'), ensure_ascii=False, indent=2).replace('\n', '\r\n')
    assert '\\u' in escaped, '转义文档必须真的含 \\uXXXX 序列'
    assert '\r\n' in crlf and '\n' in crlf, 'CRLF 文档必须同时含 CRLF 与 LF'
    assert 'schema_version' in unknown and 'tail_note' in unknown
    return [
        ('plain', plain),
        ('nested', nested),
        ('escape', escaped),
        ('unknown_keys', unknown),
        ('indent4', indent4),
        ('crlf', crlf),
    ]


def verify_splice(label: str, text: str, section: str) -> dict[str, object]:
    '''对一份文档的一个章节做切片 + 拼接 + 四道自检，返回本次实测指标。'''
    raw = text.encode('utf-8')
    source = json.loads(text)
    spans = splice_ops.top_level_spans(text)
    assert section in spans, label + ' 缺少目标章节区间：' + section
    value = new_value(section, label)

    new_raw = splice_ops.splice_raw_bytes(raw, section, value)
    new_text = new_raw.decode('utf-8')

    # ① 文档级判据：目标区间之外的前缀与后缀逐字节不变（含逗号、空白、未知键）。
    splice_ops.assert_outside_target_identical(raw, new_raw, section)
    src_start, src_end = spans[section]
    new_spans = splice_ops.top_level_spans(new_text)
    new_start, new_end = new_spans[section]
    assert new_text[:new_start] == text[:src_start], label + '/' + section + ' 前缀被改动'
    assert new_text[new_end:] == text[src_end:], label + '/' + section + ' 后缀被改动'
    assert new_text[new_start:new_end] != text[src_start:src_end], label + '/' + section + ' 目标区间没变'
    target_slice = new_text[new_start:new_end]
    if label == 'escape':
        # 源稿整份是 `\\uXXXX` 写法时，新值也必须按同一风格转义写出，不能混进未转义中文。
        assert '\\u' in target_slice, label + '/' + section + ' 新值未按转义风格写出'
        assert not any(ord(ch) > 127 for ch in target_slice), label + '/' + section + ' 新值混入未转义中文'
    if label == 'indent4':
        # 源稿是 4 空格缩进时，新值的续行必须是 4（章节外层）+ 4（值内部）个空格。
        continuation = target_slice.splitlines()[1:]
        assert len(continuation) >= 2, label + '/' + section + ' 新值不是多行'
        assert continuation[0].startswith(' ' * 8) and not continuation[0].startswith(' ' * 9), (
            label + '/' + section + ' 值首层缩进不是 8 个空格')
        assert continuation[1].startswith(' ' * 12) and not continuation[1].startswith(' ' * 13), (
            label + '/' + section + ' 值内层缩进不是 12 个空格')

    # ② 章节级判据：其余 4 章节的原始字节切片逐字节相等，且 sha256 与返回值一致。
    report = splice_ops.compare_unchanged_sections(raw, new_raw, section)
    others = [name for name in SECTIONS if name != section]
    assert set(report) == set(others), label + '/' + section + ' 未变更章节清单不符'
    for name in others:
        before = splice_ops.raw_section_slice(raw, name)
        after = splice_ops.raw_section_slice(new_raw, name)
        assert before == after, label + '/' + section + ' 章节字节被改动：' + name
        assert report[name] == hashlib.sha256(after).hexdigest(), label + '/' + section + ' sha256 不符：' + name

    # ③ 语义判据：整份回读 == 原对象深拷贝 + 只替换目标键。
    expected = copy.deepcopy(source)
    expected[section] = copy.deepcopy(value)
    assert json.loads(new_text) == expected, label + '/' + section + ' 整份对象不等于期望值'
    assert json.loads(new_text[new_start:new_end]) == value, label + '/' + section + ' 目标区间值不符'

    # ④ 幂等判据：同值二次拼接的字节与第一次完全相同。
    again = splice_ops.splice_raw_bytes(new_raw, section, value)
    assert again == new_raw, label + '/' + section + ' 二次同值拼接改变了字节'

    return {'section': section, 'source_bytes': len(raw), 'changed': True, 'others': len(others)}


def tamper_demo(label: str, text: str) -> str:
    '''把新稿前缀改 1 个字节，断言 guard 以稳定码拒绝并返回该行原文。'''
    raw = text.encode('utf-8')
    target = 'risks'
    value = new_value(target, 'tamper')
    new_text = splice_ops.splice_raw_bytes(raw, target, value).decode('utf-8')
    marker = 'splice-demo-' + label
    pos = new_text.index(marker)
    tampered = new_text[:pos] + 'S' + new_text[pos + 1:]
    assert len(tampered) == len(new_text)
    assert sum(1 for a, b in zip(tampered, new_text) if a != b) == 1, '篡改必须只动 1 个字节'
    assert tampered != new_text

    src_start = splice_ops.top_level_spans(text)[target][0]
    tampered_start = splice_ops.top_level_spans(tampered)[target][0]
    before_hash = hashlib.sha256(text[:src_start].encode('utf-8')).hexdigest()[:16]
    after_hash = hashlib.sha256(tampered[:tampered_start].encode('utf-8')).hexdigest()[:16]

    try:
        splice_ops.assert_outside_target_identical(raw, tampered.encode('utf-8'), target)
    except splice_ops.SpliceVerificationFailed as exc:
        assert exc.code == 'SPLICE_OUTSIDE_TARGET_CHANGED', '篡改拒绝码不符：' + exc.code
        assert 'before=' + before_hash in exc.message, '消息缺少 before 前缀'
        assert 'after=' + after_hash in exc.message, '消息缺少 after 前缀'
        return ('TAMPER rejected=True code=' + exc.code + ' before=' + before_hash
                + ' after=' + after_hash + ' message=' + exc.message)
    raise AssertionError('篡改未被拒绝：' + label)


def main() -> int:
    documents = build_documents()
    slices = 0
    for label, text in documents:
        stats = [verify_splice(label, text, section) for section in SECTIONS]
        slices += len(stats)
        changed = sum(1 for item in stats if item['changed'])
        print('DOC ' + label
              + ' sections=' + str(len(stats))
              + ' slices=' + str(len(stats))
              + ' source_bytes=' + str(stats[0]['source_bytes'])
              + ' target_changed=' + str(changed) + '/' + str(len(stats))
              + ' prefix_suffix_ok=True other_sections_ok=' + str(stats[0]['others']) + '/4'
              + ' object_equal=True idempotent=True')
    tamper_line = tamper_demo('plain', dict(documents)['plain'])
    print(tamper_line)
    print('RESULT: PASS docs=' + str(len(documents)) + ' slices=' + str(slices)
          + ' prefix_suffix_ok=True object_equal=True idempotent=True tamper_rejected=True')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
