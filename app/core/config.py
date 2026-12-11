'''配置只从环境变量读取；仓库里不出现任何真实地址与口令。

身份签名密钥是**启动必备**：APP_OPERATOR_SECRETS 为 JSON 对象（operator_id -> secret），
缺失、格式错误、密钥不是 32–128 位十六进制、密钥重复或 operator_id 为空一律抛 ConfigError 让进程起不来，
不存在「没有密钥就放行」的降级路径。

显式注入：get_settings(operator_secrets=...) / create_app(operator_secrets=...)
直接使用传入映射，不读也不写任何 secret 环境变量（供离线演示与测试用）。
'''
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIN_SECRET_LENGTH = 32
MAX_SECRET_LENGTH = 128
# 只接受十六进制：避免把 URL 安全字符、口令短语或带空白的值当作 HMAC 密钥。
SECRET_RE = re.compile(r'^[0-9a-fA-F]{' + str(MIN_SECRET_LENGTH) + ',' + str(MAX_SECRET_LENGTH) + r'}$')


class ConfigError(RuntimeError):
    '''配置缺失：宁可不启动，也不降级放行。'''


@dataclass(frozen=True)
class Settings:
    database_url: str
    daily_limit: int
    model_gateway_mode: str
    model_gateway_url: str | None
    review_queue_mode: str
    review_queue_url: str | None
    prompt_template_path: Path
    event_plan_schema_path: Path
    default_org_id: str
    default_site_id: str
    default_staff_id: str
    operator_header: str
    signature_header: str
    timestamp_header: str
    operator_secrets: dict[str, str]
    signature_window_seconds: int


def normalize_secrets(raw: Mapping[str, str]) -> dict[str, str]:
    '''校验 operator_id -> secret 映射；任何一个不合格都拒绝启动。'''
    if not isinstance(raw, Mapping) or not raw:
        raise ConfigError('APP_OPERATOR_SECRETS 未配置：服务拒绝在无法校验身份签名的情况下启动')
    secrets: dict[str, str] = {}
    owners: dict[str, str] = {}
    for operator_id, secret in raw.items():
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ConfigError('APP_OPERATOR_SECRETS 含空 operator_id')
        if not isinstance(secret, str) or not SECRET_RE.fullmatch(secret.strip()):
            raise ConfigError(
                'APP_OPERATOR_SECRETS 中 ' + str(operator_id) + ' 的密钥不合格：必须是 '
                + str(MIN_SECRET_LENGTH) + '–' + str(MAX_SECRET_LENGTH) + ' 位十六进制字符'
            )
        value = secret.strip()
        if value in owners:
            raise ConfigError(
                'APP_OPERATOR_SECRETS 中 ' + str(operator_id) + ' 与 ' + owners[value] + ' 的密钥重复'
            )
        owners[value] = operator_id
        secrets[operator_id] = value
    return secrets


def load_settings(operator_secrets: Mapping[str, str] | None = None) -> Settings:
    if operator_secrets is None:
        raw = os.environ.get('APP_OPERATOR_SECRETS', '').strip()
        if not raw:
            raise ConfigError('APP_OPERATOR_SECRETS 未配置：服务拒绝在无法校验身份签名的情况下启动')
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError('APP_OPERATOR_SECRETS 不是合法 JSON 对象') from exc
        secrets = normalize_secrets(parsed)
    else:
        secrets = normalize_secrets(operator_secrets)
    return Settings(
        database_url=os.environ.get('DATABASE_URL', ''),
        daily_limit=int(os.environ.get('OPS_DAILY_LIMIT', '20')),
        model_gateway_mode=os.environ.get('MODEL_GATEWAY_MODE', 'stub'),
        model_gateway_url=os.environ.get('MODEL_GATEWAY_URL') or None,
        review_queue_mode=os.environ.get('REVIEW_QUEUE_MODE', 'stub'),
        review_queue_url=os.environ.get('REVIEW_QUEUE_URL') or None,
        prompt_template_path=PROJECT_ROOT / 'prompts' / 'ops' / 'event_plan_section' / 'v1.md',
        event_plan_schema_path=PROJECT_ROOT / 'schemas' / 'ops' / 'event_plan.v1.json',
        default_org_id=os.environ.get('DEFAULT_ORG_ID', 'org-demo'),
        default_site_id=os.environ.get('DEFAULT_SITE_ID', 'site-demo'),
        default_staff_id=os.environ.get('DEFAULT_STAFF_ID', 'staff-demo'),
        operator_header=os.environ.get('APP_OPERATOR_HEADER', 'X-Operator-Id'),
        signature_header=os.environ.get('APP_SIGNATURE_HEADER', 'X-Operator-Signature'),
        timestamp_header=os.environ.get('APP_TIMESTAMP_HEADER', 'X-Operator-Timestamp'),
        operator_secrets=secrets,
        signature_window_seconds=int(os.environ.get('APP_SIGNATURE_WINDOW_SECONDS', '120')),
    )


_settings: Settings | None = None


def get_settings(operator_secrets: Mapping[str, str] | None = None) -> Settings:
    '''显式传入映射时直接构造，不读环境里的 secret；否则按环境变量缓存。'''
    global _settings
    if operator_secrets is not None:
        return load_settings(operator_secrets)
    if _settings is None:
        _settings = load_settings()
    return _settings
