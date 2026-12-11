# APP_OPERATOR_SECRETS 启动校验：长度、十六进制、operator_id 非空、值不重复。
from __future__ import annotations

import pytest

from app.core.config import ConfigError, normalize_secrets


def test_too_short_secret_is_rejected_with_operator_id():
    with pytest.raises(ConfigError) as exc:
        normalize_secrets({'ops_demo': 'a' * 31})
    message = str(exc.value)
    assert 'ops_demo' in message
    assert '32' in message


def test_non_hex_secret_is_rejected_with_operator_id():
    with pytest.raises(ConfigError) as exc:
        normalize_secrets({'ops_lead': 'z' * 32})
    message = str(exc.value)
    assert 'ops_lead' in message
    assert '十六进制' in message


def test_empty_operator_id_is_rejected():
    with pytest.raises(ConfigError) as exc:
        normalize_secrets({'   ': 'a' * 32})
    assert 'operator_id' in str(exc.value)


def test_duplicate_secret_value_is_rejected():
    with pytest.raises(ConfigError) as exc:
        normalize_secrets({'ops_demo': 'a' * 32, 'ops_lead': 'a' * 32})
    assert '重复' in str(exc.value)


def test_too_long_secret_is_rejected():
    with pytest.raises(ConfigError) as exc:
        normalize_secrets({'ops_demo': 'a' * 129})
    assert 'ops_demo' in str(exc.value)
