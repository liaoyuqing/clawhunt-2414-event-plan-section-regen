'''离线演示的环境隔离：demo 不写任何 secret 环境变量，密钥每跑随机生成并显式注入。'''
from __future__ import annotations

import os
import re

from app import demo

SECRET_KEYS = ('APP_OPERATOR_SECRETS',)
NON_SECRET_KEYS = ('DATABASE_URL', 'OPS_DAILY_LIMIT', 'MODEL_GATEWAY_MODE', 'REVIEW_QUEUE_MODE')


def test_demo_does_not_mutate_environ(monkeypatch, capsys):
    for key in SECRET_KEYS:
        monkeypatch.delenv(key, raising=False)
    # demo 会写这些非密钥变量；登记原值，用例结束后由 monkeypatch 还原。
    for key in NON_SECRET_KEYS:
        monkeypatch.setenv(key, os.environ.get(key, ''))

    exit_code = demo.main()

    assert exit_code == 0
    for key in SECRET_KEYS:
        assert key not in os.environ
    out = capsys.readouterr().out
    assert 'AC1 other_sections_byte_identical=True' in out
    assert 'AC4 original_unchanged=True' in out


def test_demo_accepts_env_without_secrets():
    '''demo 源文件不出现 setdefault/硬编码密钥，生产路径只从环境读 APP_OPERATOR_SECRETS。'''
    source = open(demo.__file__, encoding='utf-8').read()
    assert 'setdefault' not in source
    assert 'demo-only' + '-secret' not in source
    assert ('APP_OPERATOR_' + 'HMAC_SECRET') not in source


def test_demo_source_contains_no_32_hex_literal():
    '''demo 里不能有任何 32 位十六进制默认密钥字面量。'''
    source = open(demo.__file__, encoding='utf-8').read()
    assert re.findall(r'(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])', source) == []
