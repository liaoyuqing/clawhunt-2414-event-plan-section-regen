'''与生产一致的请求签名工具：测试与取证脚本共用同一份签名算法（app.api.deps.sign_request）。

为什么要 AuthedClient：签名覆盖 method / path / body，静态 header 无法复用，
只能在发请求前按真实内容现算。
'''
from __future__ import annotations

import time

import httpx
from fastapi.testclient import TestClient

from app.api.deps import sign_request
from app.core.canonical import canonical_path
from tests.fixtures import (
    OPERATOR_HEADER,
    OPERATOR_ID,
    OPERATOR_SECRET,
    OPERATOR_SECRETS,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
)


def _secret_for(operator_id: str, secret: str | None) -> str:
    '''未显式给 secret 时按 operator_id 取测试映射；未知 id 用默认值，服务端仍会 401。'''
    if secret is not None:
        return secret
    return OPERATOR_SECRETS.get(operator_id, OPERATOR_SECRET)


def signed_headers(
    *,
    method: str,
    path: str,
    body: bytes = b'',
    operator_id: str = OPERATOR_ID,
    timestamp: int | None = None,
    secret: str | None = None,
) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    resolved = _secret_for(operator_id, secret)
    return {
        OPERATOR_HEADER: operator_id,
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: sign_request(resolved, operator_id, ts, method, canonical_path(path), body),
    }


class AuthedClient(TestClient):
    '''每次都按真实 method/path/body 现签的测试客户端。'''

    def __init__(
        self,
        app,
        *,
        operator_id: str = OPERATOR_ID,
        secret: str | None = None,
        clock: float | None = None,
    ) -> None:
        super().__init__(app)
        self.operator_id = operator_id
        self.secret = _secret_for(operator_id, secret)
        self.clock = clock
        self._seq = 0
        # 固定基准秒，再按调用序号递减：即使两次请求跨过秒边界，时间戳也不会重合。
        self._base = int(time.time() if clock is None else clock)

    def send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        self._seq += 1
        # 时间戳在 ±120s 窗口内按调用序号递减：同一秒内的多次相同请求
        # 签名也不同，不会误判为重放；重放用例用固定时间戳显式构造。
        timestamp = str(self._base - (self._seq % 30))
        body = request.content or b''
        # 路径串由协议层的 canonical_path 定义，服务端验签与客户端签名调用同一函数。
        signature = sign_request(
            self.secret, self.operator_id, timestamp, request.method, canonical_path(request.url.path), body
        )
        request.headers[OPERATOR_HEADER] = self.operator_id
        request.headers[TIMESTAMP_HEADER] = timestamp
        request.headers[SIGNATURE_HEADER] = signature
        return super().send(request, **kwargs)
