'''模型网关客户端（S5-GW 对接点）。

本单只用接口桩，模型调用**必须可桩、可离线跑**：
- StubModelGateway：进程内实现，记录每次调用的 prompt / section / schema_id，
  便于断言「整稿上下文进了 prompt」「只调用了 1 次模型」。
- HttpModelGateway：真实网关就绪后替换的实现，字段映射见 README。
'''
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class GatewayCall:
    feature_code: str
    schema_id: str
    section: str
    prompt: str
    sub_schema: dict[str, Any]


class ModelGateway(Protocol):
    def generate_section(
        self,
        *,
        feature_code: str,
        schema_id: str,
        section: str,
        prompt: str,
        sub_schema: dict[str, Any],
        current_section: Any,
    ) -> Any:
        ...  # 返回模型给出的章节 JSON（顶层键恰好是该 section）


def _rewrite_agenda(items: list[Any]) -> list[Any]:
    out = copy.deepcopy(items)
    for item in out:
        if isinstance(item, dict) and isinstance(item.get('title'), str):
            item['title'] = item['title'] + '（重写稿）'
    return out


def _rewrite_roles(items: list[Any]) -> list[Any]:
    out = copy.deepcopy(items)
    for item in out:
        if isinstance(item, dict) and isinstance(item.get('tasks'), list) and item['tasks']:
            item['tasks'][0] = str(item['tasks'][0]) + '（重写稿）'
    return out


def _rewrite_materials(items: list[Any]) -> list[Any]:
    out = copy.deepcopy(items)
    for item in out:
        if isinstance(item, dict) and isinstance(item.get('quantity'), int):
            item['quantity'] = item['quantity'] + 1
    return out


def _rewrite_promotion(items: list[Any]) -> list[Any]:
    out = copy.deepcopy(items)
    for item in out:
        if isinstance(item, dict) and isinstance(item.get('content'), str):
            item['content'] = item['content'] + '（重写稿）'
    return out


def _rewrite_risks(items: list[Any]) -> list[Any]:
    out = copy.deepcopy(items)
    for item in out:
        if isinstance(item, dict) and isinstance(item.get('mitigation'), str):
            item['mitigation'] = item['mitigation'] + '（重写稿）'
    return out


REWRITERS = {
    'agenda': _rewrite_agenda,
    'roles': _rewrite_roles,
    'materials': _rewrite_materials,
    'promotion_plan': _rewrite_promotion,
    'risks': _rewrite_risks,
}


@dataclass
class StubModelGateway:
    '''离线桩：按当前章节产出一份确定性改写，保证输出仍满足子 Schema。'''

    calls: list[GatewayCall] = field(default_factory=list)
    forced_outputs: dict[str, Any] = field(default_factory=dict)

    def generate_section(
        self,
        *,
        feature_code: str,
        schema_id: str,
        section: str,
        prompt: str,
        sub_schema: dict[str, Any],
        current_section: Any,
    ) -> Any:
        self.calls.append(
            GatewayCall(
                feature_code=feature_code,
                schema_id=schema_id,
                section=section,
                prompt=prompt,
                sub_schema=sub_schema,
            )
        )
        if section in self.forced_outputs:
            return copy.deepcopy(self.forced_outputs[section])
        if section not in REWRITERS or not isinstance(current_section, list):
            return copy.deepcopy(current_section)
        return {section: REWRITERS[section](current_section)}

    @property
    def call_count(self) -> int:
        return len(self.calls)


class HttpModelGateway:
    '''真实模型网关客户端。字段映射见 README「对接点」一节。'''

    def __init__(self, base_url: str, timeout_s: float = 90.0) -> None:
        self.base_url = base_url.rstrip('/')
        self.timeout_s = timeout_s
        self.calls: list[GatewayCall] = []

    def generate_section(
        self,
        *,
        feature_code: str,
        schema_id: str,
        section: str,
        prompt: str,
        sub_schema: dict[str, Any],
        current_section: Any,
    ) -> Any:
        import httpx  # 延迟导入：离线自测不需要网络栈

        self.calls.append(
            GatewayCall(
                feature_code=feature_code,
                schema_id=schema_id,
                section=section,
                prompt=prompt,
                sub_schema=sub_schema,
            )
        )
        payload = {
            'feature_code': feature_code,
            'schema_id': schema_id,
            'section': section,
            'prompt': prompt,
            'response_format': 'json_schema',
            'sub_schema': sub_schema,
        }
        with httpx.Client(timeout=self.timeout_s) as client:
            resp = client.post(self.base_url + '/v1/generate', json=payload)
            resp.raise_for_status()
            data = resp.json()
        content = data.get('content', data)
        if isinstance(content, str):
            content = json.loads(content)
        return content
