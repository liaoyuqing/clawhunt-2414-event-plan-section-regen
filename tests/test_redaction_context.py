"""脱敏的反向约束：普通数字逐字保留，真实 PII 才替换。"""
from __future__ import annotations

from app.ops.redact import redact_pii

PHONE = '13800138000'
ID_CARD = '11010519491231002X'
CARD = '4111111111111111'


def test_redaction_does_not_touch_ordinary_numbers():
    text = (
        '订单号 202612091234567891，金额 1234567890，'
        '时间 2026-12-09T15:00:00+08:00，批次 BATCH-20261209-001'
    )
    out, counts = redact_pii(text)
    assert out == text, '订单号/金额/时间戳/批次号不得被当成 PII'
    assert counts == {}


def test_real_pii_is_replaced_with_placeholders():
    text = '手机 ' + PHONE + '，身份证 ' + ID_CARD + '，卡号 ' + CARD
    out, counts = redact_pii(text)
    assert out == '手机 <PHONE>，身份证 <ID>，卡号 <CARD>'
    assert counts == {'PHONE': 1, 'ID': 1, 'CARD': 1}
