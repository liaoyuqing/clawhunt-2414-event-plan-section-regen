# POST /api/ops/event-plans/{draft_id}/sections/{section}/regenerate
# 活动方案分节重写：只重生成指定章节，另起一份新草稿进复核队列，原草稿保持不变。
#
# 安全基线：
# 1) 身份真实校验（operators 表 + 401/403），不信任裸请求头；
# 2) 入参校验：draft_id 正则、section 枚举白名单、instruction <=200 个 Unicode 码点，
#    请求体 <=8KB（超限 413），非法一律 4xx；
# 3) 查询全部走 SQLAlchemy 参数化，无字符串拼接。
from __future__ import annotations

import asyncio
import re
import uuid
from enum import Enum
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import authenticate_operator
from app.api.rate_limit import RateLimiter, build_rate_limiter
from app.core.db import get_session
from app.core.errors import ApiError
from app.ops.canonical import CanonicalDrift
from app.ops.event_plan_schema import SECTIONS, SECTION_LABELS
from app.ops.service import MAX_INSTRUCTION_CHARS, regenerate_section
from app.ops.splice import SpliceVerificationFailed

router = APIRouter(prefix='/api/ops/event-plans', tags=['ops-event-plan'])

DRAFT_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
MAX_REQUEST_BYTES = 8 * 1024
MODEL_TIMEOUT_SECONDS = 30
# 进程级并发上限：每个请求最多占 1 个工作线程与 1 个 DB 连接，避免慢请求耗尽连接池。
MODEL_SEMAPHORE = asyncio.Semaphore(8)


class SectionEnum(str, Enum):
    '''路径参数白名单：非法值由 FastAPI 在进入业务前判 422。'''

    agenda = 'agenda'
    roles = 'roles'
    materials = 'materials'
    promotion_plan = 'promotion_plan'
    risks = 'risks'


async def enforce_request_size(request: Request) -> None:
    '''请求体硬上限 8KB；先看 Content-Length，再读取缓存 body 复核。超限 413，不截断。'''
    declared = request.headers.get('content-length')
    if declared is not None:
        try:
            size = int(declared)
        except ValueError:
            size = -1
        if size > MAX_REQUEST_BYTES:
            raise ApiError(
                413,
                'REQUEST_TOO_LARGE',
                '请求体不能超过 ' + str(MAX_REQUEST_BYTES) + ' 字节',
                detail={'max_bytes': MAX_REQUEST_BYTES, 'content_length': declared},
            )
    body = await request.body()
    if len(body) > MAX_REQUEST_BYTES:
        raise ApiError(
            413,
            'REQUEST_TOO_LARGE',
            '请求体不能超过 ' + str(MAX_REQUEST_BYTES) + ' 字节',
            detail={'max_bytes': MAX_REQUEST_BYTES, 'actual_bytes': len(body)},
        )


class RegenerateRequest(BaseModel):
    # 上限校验放在 service 层（统一 INSTRUCTION_TOO_LONG 错误体），
    # 这里不设 max_length，避免 FastAPI 通用校验体抢先返回导致错误码不一致。
    instruction: str = Field(default='')


class RegenerateResponse(BaseModel):
    draft_id: str
    job_id: str
    parent_job_id: str
    parent_draft_id: str
    section: str
    section_label: str
    operator_id: str
    unchanged_sections: list[str]
    section_hashes: dict[str, str]
    section_byte_hashes: dict[str, str]
    outbox_id: str
    review_queue_item_id: str = ''
    daily_limit_used: int
    daily_limit: int
    content: dict[str, Any]


def _parse_draft_id(raw: str) -> uuid.UUID:
    if not DRAFT_ID_PATTERN.match(raw or ''):
        raise ApiError(
            422,
            'INVALID_DRAFT_ID',
            'draft_id 格式不合法',
            detail=[
                {
                    'loc': ['path', 'draft_id'],
                    'msg': 'draft_id 必须匹配 ' + DRAFT_ID_PATTERN.pattern,
                    'type': 'value_error',
                    'input': raw,
                }
            ],
        )
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError) as exc:
        raise ApiError(
            422,
            'INVALID_DRAFT_ID',
            'draft_id 不是合法的 UUID 标识',
            detail=[
                {
                    'loc': ['path', 'draft_id'],
                    'msg': 'draft_id 必须是 UUID',
                    'type': 'value_error',
                    'input': raw,
                }
            ],
        ) from exc


async def _run_regeneration(**kwargs: Any) -> Any:
    '''把同步编排（含模型调用）放到工作线程，信号量限制并发，超时 30s 返回 504。'''
    try:
        async with asyncio.timeout(MODEL_TIMEOUT_SECONDS):
            async with MODEL_SEMAPHORE:
                return await run_in_threadpool(regenerate_section, **kwargs)
    except TimeoutError as exc:
        raise ApiError(
            504,
            'MODEL_TIMEOUT',
            '模型调用超时',
            detail={'timeout_seconds': MODEL_TIMEOUT_SECONDS},
        ) from exc
    except CanonicalDrift as exc:
        # 只来自写路径：本服务自己生成的新草稿必须逐字节等于规范化序列化。
        # 入站既有草稿的缩进/键序/转义写法不同不会走到这里（读路径不做规范化校验）。
        raise ApiError(
            409,
            'CANONICAL_DRIFT',
            '入库文本与规范化字节不一致，已拒绝写入',
            detail={
                'expected_sha256': exc.expected_sha256,
                'actual_sha256': exc.actual_sha256,
            },
        ) from exc
    except SpliceVerificationFailed as exc:
        # 字节拼接自检失败（其余章节字节变化 / 非幂等）：500，且不产生新草稿。
        raise ApiError(
            500,
            'SPLICE_VERIFICATION_FAILED',
            '拼接自检未通过，已拒绝写入新草稿',
            detail={'code': exc.code},
        ) from exc


def get_rate_limiter(request: Request) -> RateLimiter:
    '''取应用级限流器：lifespan 装配好就用它，非 lifespan 启动（直接构造的测试客户端）时按需挂上。'''
    limiter = getattr(request.app.state, 'rate_limiter', None)
    if limiter is None:
        limiter = build_rate_limiter()
        request.app.state.rate_limiter = limiter
    return limiter


def enforce_rate_limit(request: Request, operator_id: str) -> None:
    '''按 operator_id 限流：超限 429 RATE_LIMITED 并带 Retry-After；在调模型、扣配额之前判定。'''
    decision = get_rate_limiter(request).check(operator_id)
    if decision.allowed:
        return
    raise ApiError(
        429,
        'RATE_LIMITED',
        '请求过于频繁，请稍后重试',
        detail={
            'limit': decision.limit,
            'window_seconds': decision.window_seconds,
            'used': decision.used,
            'scope': 'operator',
        },
        extra={'retry_after': decision.retry_after},
        headers={'Retry-After': str(decision.retry_after)},
    )


@router.post(
    '/{draft_id}/sections/{section}/regenerate',
    response_model=RegenerateResponse,
    status_code=202,
    summary='活动方案分节重写（只重生成指定章节并另起草稿）',
    dependencies=[Depends(enforce_request_size)],
)
async def regenerate_event_plan_section(
    draft_id: str,
    section: SectionEnum,
    payload: RegenerateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> RegenerateResponse:
    operator_id = authenticate_operator(request, session)
    # 身份确认后先限流：超限请求不解析 draft_id、不查草稿、不扣配额、不调模型。
    enforce_rate_limit(request, operator_id)
    parsed_id = _parse_draft_id(draft_id)
    result = await _run_regeneration(
        session=session,
        draft_id=parsed_id,
        section=section.value,
        instruction=payload.instruction,
        gateway=request.app.state.model_gateway,
        staff_id=operator_id,
        org_id=request.app.state.org_id,
        site_id=request.app.state.site_id,
        settings=request.app.state.settings,
    )
    return RegenerateResponse(
        draft_id=result.draft_id,
        job_id=result.job_id,
        parent_job_id=result.parent_job_id,
        parent_draft_id=result.parent_draft_id,
        section=result.section,
        section_label=SECTION_LABELS.get(result.section, result.section),
        operator_id=operator_id,
        unchanged_sections=result.unchanged_sections,
        section_hashes=result.section_hashes,
        section_byte_hashes=result.section_byte_hashes,
        outbox_id=result.outbox_id,
        daily_limit_used=result.quota.used,
        daily_limit=result.quota.limit,
        content=result.content,
    )


@router.get('/sections', summary='可重写的章节枚举')
def list_sections() -> dict[str, Any]:
    return {
        'sections': [{'key': key, 'label': SECTION_LABELS[key]} for key in SECTIONS],
        'max_instruction_chars': MAX_INSTRUCTION_CHARS,
    }
