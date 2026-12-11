'''统一错误模型：业务异常都走 ApiError，由 app.main 的异常处理器统一输出。'''
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    '''业务异常。status_code 与 code 是对外契约，detail 里放可判定的结构化信息。'''

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        detail: Any = None,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = detail
        self.extra = extra or {}
        # 需要响应头的错误（如 429 的 Retry-After）在这里带出，统一由异常处理器写到响应上。
        self.headers = headers or {}

    def to_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {'code': self.code, 'message': self.message}
        if self.detail is not None:
            body['detail'] = self.detail
        body.update(self.extra)
        return body


def unknown_section(section: str, allowed: list[str]) -> ApiError:
    return ApiError(
        422,
        'UNKNOWN_SECTION',
        'section 不在允许取值范围内',
        detail=[
            {
                'loc': ['path', 'section'],
                'msg': 'section 必须是 ' + ' / '.join(allowed) + ' 之一',
                'type': 'value_error',
                'input': section,
            }
        ],
        extra={'allowed': allowed},
    )
