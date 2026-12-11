'''FastAPI 应用装配。

依赖注入用 app.state：模型网关 / 复核队列 / 计数器都是接口桩，
真实实现就绪后只改 create_app 的三行（README「对接点」一节写明）。
'''
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.ops.event_plans import router as event_plans_router
from app.clients.model_gateway import HttpModelGateway, ModelGateway, StubModelGateway
from app.clients.review_queue import HttpReviewQueue, ReviewQueue, StubReviewQueue
from app.core.config import get_settings
from app.core.errors import ApiError
from app.api.deps import ReplayGuard
from app.api.rate_limit import build_rate_limiter
from app.ops.event_plan_schema import SECTIONS
from app.ops.prompt_template import PromptValueRejected
from app.ops.service import ModelOutputRejected


def build_model_gateway(settings) -> ModelGateway:
    if settings.model_gateway_mode == 'http' and settings.model_gateway_url:
        return HttpModelGateway(settings.model_gateway_url)
    return StubModelGateway()


def build_review_queue(settings) -> ReviewQueue:
    if settings.review_queue_mode == 'http' and settings.review_queue_url:
        return HttpReviewQueue(settings.review_queue_url)
    return StubReviewQueue()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    app.state.model_gateway = build_model_gateway(settings)
    app.state.review_queue = build_review_queue(settings)
    # 签名重放保护：120s 窗口内同一个签名只允许出现一次（窗口只限制时钟偏差）。
    app.state.signature_guard = ReplayGuard(settings.signature_window_seconds)
    # 限流器随进程装配：配了 Redis 就跨实例共享计数，否则进程内滑动窗口。
    app.state.rate_limiter = build_rate_limiter()
    app.state.org_id = settings.default_org_id
    app.state.site_id = settings.default_site_id
    yield


def register_validation_error_handler(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 路径参数 section 由 SectionEnum 在框架层校验；这里只把默认 422 映射成业务错误码，
        # 保留 FastAPI 原始 errors（loc/type/msg/input），不改变 422 状态码。
        errors = jsonable_encoder(exc.errors())
        section_error = any(tuple(err.get('loc', ()))[-2:] == ('path', 'section') for err in errors)
        if section_error:
            return JSONResponse(
                status_code=422,
                content={
                    'code': 'UNKNOWN_SECTION',
                    'message': 'section 不在允许取值范围内',
                    'allowed': list(SECTIONS),
                    'detail': errors,
                },
            )
        return JSONResponse(
            status_code=422,
            content={'code': 'VALIDATION_ERROR', 'message': '请求参数不合法', 'detail': errors},
        )


def create_app(operator_secrets: dict[str, str] | None = None) -> FastAPI:
    # 启动即校验配置：缺 APP_OPERATOR_SECRETS 直接 fail fast，不带降级路径启动。
    # 传入 operator_secrets 时直接使用该映射，不读也不写任何 secret 环境变量。
    settings = get_settings(operator_secrets)
    app = FastAPI(
        title='会员空间平台 · 运营辅助（活动方案分节重写）',
        version='1.0.0',
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.operator_secrets = settings.operator_secrets
    app.include_router(event_plans_router)

    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_body(),
            headers=exc.headers or None,
        )

    register_validation_error_handler(app)

    @app.exception_handler(PromptValueRejected)
    async def _prompt_value_rejected(request: Request, exc: PromptValueRejected) -> JSONResponse:
        # 插入值仍可能闭合数据区时拒绝拼接；不把值回显到响应。
        return JSONResponse(
            status_code=500,
            content={'code': 'PROMPT_VALUE_REJECTED', 'message': '提示词插入值未通过边界校验'},
        )

    @app.exception_handler(ModelOutputRejected)
    async def _model_output_rejected(request: Request, exc: ModelOutputRejected) -> JSONResponse:
        # 越界输出整份丢弃：只有 failed 任务行，没有草稿、不入复核队列、不对外发送。
        return JSONResponse(
            status_code=502,
            content={
                'code': 'MODEL_OUTPUT_REJECTED',
                'message': '模型输出越界（含目标章节之外的键或内容），已整份丢弃且未写草稿',
                'job_id': exc.job_id,
                'section': exc.section,
                'expected_keys': [exc.section],
                'offending_keys': exc.offending,
            },
        )

    @app.get('/healthz', summary='健康检查')
    def healthz() -> dict[str, Any]:
        return {'status': 'ok'}

    return app


def __getattr__(name: str):
    '''按需构建 ASGI 应用。

    import 本模块时不读任何 secret 环境变量；只有真正取 `app`（如 uvicorn app.main:app）
    时才调用 create_app()，配置缺失仍在此刻 fail fast。
    '''
    if name == 'app':
        return create_app()
    raise AttributeError(name)
