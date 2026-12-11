"""协议层 canonical_path 与服务端 _canonical_path 必须逐字符一致。"""
from __future__ import annotations

import pytest
from starlette.requests import Request

from app.api.deps import _canonical_path, sign_request
from app.core.canonical import canonical_path
from tests.fixtures import OPERATOR_ID, OPERATOR_SECRET
from tests.signing import signed_headers


CASES = [
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate',
    ),
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/%E4%B8%AD%E6%96%87/regenerate',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/中文/regenerate',
    ),
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/a%2Fb/regenerate',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/a/b/regenerate',
    ),
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate/',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate/',
    ),
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate?x=1&y=%E4%B8%AD',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate',
    ),
    (
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate?',
        '/api/ops/event-plans/7f0c1f36-6a0d-4a5e-9d3e-2b1c8a9e4f00/sections/agenda/regenerate',
    ),
]


def _server_request(raw_path: str) -> Request:
    path, _, query = raw_path.partition('?')
    scope = {
        'type': 'http',
        'http_version': '1.1',
        'method': 'POST',
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode('ascii'),
        'query_string': query.encode('ascii'),
        'headers': [],
        'server': ('testserver', 80),
        'client': ('testclient', 50000),
        'root_path': '',
    }
    return Request(scope)


@pytest.mark.parametrize('raw_path,expected', CASES)
def test_client_and_server_canonical_path_agree(raw_path: str, expected: str) -> None:
    request = _server_request(raw_path)
    server_path = _canonical_path(request)
    client_path = canonical_path(raw_path)
    assert client_path == server_path == expected

    # 客户端实际签名用的就是 client_path；用同一时间戳复算，确认 headers 可复现。
    headers = signed_headers(method='POST', path=raw_path, body=b'{}')
    ts = headers['X-Operator-Timestamp']
    assert headers['X-Operator-Signature'] == sign_request(
        OPERATOR_SECRET, OPERATOR_ID, ts, 'POST', client_path, b'{}'
    )
