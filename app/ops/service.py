'''分节重写编排：校验 → 调网关 → 子 Schema 校验 → 拼装 → 新草稿入复核队列。

关键不变式：
1. 只有源草稿 status == pending_review 才允许，其余状态 409 且**不产生任何副作用**
   （不扣额度、不调模型、不建草稿、不入队）。
2. 新稿由原始字节拼接：未改章节的字节区间从不反序列化再序列化，构造性保证逐字节一致。
3. 原草稿一行都不改：只读、只 INSERT 新草稿。
4. 章节重写计入与整篇生成共用的每日上限。
5. 输出只进复核队列，客户端没有任何对外发送方法。
'''
from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.clients.model_gateway import ModelGateway
from app.core.config import PROJECT_ROOT, Settings, get_settings
from app.core.db_lock import WriteLockUnavailable, is_busy_error
from app.core.errors import ApiError
from app.models.ops_event_plan_draft import OpsEventPlanDraft
from app.models.ops_job import OpsJob
from app.models.review_outbox import ReviewOutbox
from app.ops.event_plan_schema import SECTIONS, SECTION_LABELS, subschema_for
from app.ops.instruction_guard import MAX_INSTRUCTION_CHARS as GUARD_MAX_INSTRUCTION_CHARS
from app.ops.instruction_guard import InstructionError, instruction_json, sanitize_instruction
from app.ops.canonical import (
    assert_canonical,
    canonical_text,
    is_canonical,
    persist_content,
    section_hashes,
    unchanged_sections,
)
from app.ops.json_spans import JsonSpanError
from app.ops.prompt_redact import mask_non_target_fields
from app.ops.prompt_template import _neutralize, load_template
from app.ops.redact import merge_counts, redact_json, redact_pii
from app.ops.quota import QuotaDecision, consume, peek
from app.ops.section_validation import validate_section
from app.ops.source_gate import gate_source_text
from app.ops.strict_json import strict_dumps
from app.ops.splice import (
    SpliceVerificationFailed,
    compare_unchanged_sections,
    section_byte_sha256,
    splice_raw_text,
)
from tools.extract_section_schema import extract

FEATURE_CODE = 'ops.event_plan_section'
SCHEMA_ID = 'ops.event_plan'
ALLOWED_STATUS = 'pending_review'
MAX_INSTRUCTION_CHARS = GUARD_MAX_INSTRUCTION_CHARS
DEFAULT_PROMPT_PATH = PROJECT_ROOT / 'prompts' / 'ops' / 'event_plan_section' / 'v1.md'
FORBIDDEN_KEYS = frozenset({'__proto__', 'constructor', 'prototype'})
MAX_OUTPUT_DEPTH = 5
MAX_OUTPUT_ITEMS = 1000


@dataclass
class RegenerateResult:
    draft_id: str
    job_id: str
    parent_job_id: str
    parent_draft_id: str
    section: str
    content: dict[str, Any]
    unchanged_sections: list[str]
    section_hashes: dict[str, str]
    section_byte_hashes: dict[str, str]
    outbox_id: str
    quota: QuotaDecision


class ModelOutputRejected(Exception):
    '''模型输出越界：目标章节之外的键 / 非该章节内容。整份输出丢弃，任务置 failed，不写草稿。'''

    def __init__(self, *, section: str, offending: list[str], job_id: str | None) -> None:
        super().__init__('模型输出越界：' + ','.join(offending or ['<missing-target-section>']))
        self.section = section
        self.offending = offending
        self.job_id = job_id


def _reject_constant(token: str) -> None:
    '''json.loads 的 parse_constant 钩子：Infinity / -Infinity / NaN 一律 502。'''
    raise ApiError(
        502,
        'MODEL_OUTPUT_INVALID',
        '模型输出包含非有限数值（' + token + '），整份输出已丢弃',
        detail={'reason': 'non_finite_number', 'constant': token},
    )


def _assert_safe_structure(value: Any, depth: int = 0) -> None:
    '''在进入业务校验前限制模型输出的结构，避免超深/超大/保留键对象进入内存。'''
    if depth > MAX_OUTPUT_DEPTH:
        raise ApiError(
            502,
            'MODEL_OUTPUT_TOO_LARGE',
            '模型输出嵌套过深',
            detail={'max_depth': MAX_OUTPUT_DEPTH},
        )
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_KEYS:
                raise ApiError(
                    502,
                    'MODEL_OUTPUT_REJECTED',
                    '模型输出包含保留键',
                    detail={'offending_keys': [key]},
                )
            _assert_safe_structure(child, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_OUTPUT_ITEMS:
            raise ApiError(
                502,
                'MODEL_OUTPUT_TOO_LARGE',
                '模型输出数组过长',
                detail={'max_items': MAX_OUTPUT_ITEMS},
            )
        for child in value:
            _assert_safe_structure(child, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        # 非有限数（含 1e400 这类标准数字字面量解析后溢出成 inf）不是合法 JSON 数值。
        # 与 strict_dumps 用同一个错误码与 reason，调用方只需判定一种 502。
        raise ApiError(
            502,
            'MODEL_OUTPUT_INVALID',
            '模型输出包含非有限数值（Infinity/NaN），整份输出已丢弃',
            detail={'reason': 'non_finite_number'},
        )


def parse_model_output(raw_output: Any) -> dict[str, Any]:
    """把模型原始输出解析成 JSON 对象；真实响应可能带 Markdown 代码围栏。

    只剥离开头/结尾的围栏行，不修改 JSON 内容本身；解析失败统一 502。
    解析后先限制嵌套深度/数组长度、拒绝原型链保留键与非有限常量；
    目标章节的顶层白名单由 _generate_valid_section 的 offending/missing 分支执行（保留 failed 审计）。
    该函数也是测试夹具（tests/fixtures/real_model_responses.py）进入真实校验链的入口。
    """
    payload = raw_output
    if isinstance(payload, str):
        text = payload.strip()
        if text.startswith('```'):
            lines = text.splitlines()
            lines = lines[1:]  # 去掉 ```json 这一行
            if lines and lines[-1].strip() == '```':
                lines = lines[:-1]
            text = '\n'.join(lines).strip()
        try:
            payload = json.loads(text, parse_constant=_reject_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ApiError(
                502,
                'MODEL_OUTPUT_NOT_JSON',
                '模型输出不是合法 JSON',
                detail={'parse_error': str(exc)},
            ) from exc
    if not isinstance(payload, dict):
        raise ApiError(502, 'MODEL_OUTPUT_NOT_OBJECT', '模型输出不是 JSON 对象', detail={'type': type(payload).__name__})
    _assert_safe_structure(payload)
    return payload


def _now() -> datetime:
    return datetime.now(timezone.utc)


def load_draft(session: Session, draft_id: uuid.UUID, org_id: str) -> OpsEventPlanDraft:
    stmt = select(OpsEventPlanDraft).where(
        OpsEventPlanDraft.id == draft_id,
        OpsEventPlanDraft.org_id == org_id,
        OpsEventPlanDraft.deleted_at.is_(None),
    )
    draft = session.execute(stmt).scalar_one_or_none()
    if draft is None:
        raise ApiError(404, 'DRAFT_NOT_FOUND', '草稿不存在', detail={'draft_id': str(draft_id)})
    return draft


def _acquire_sqlite_write_lock(session: Session, draft_id: uuid.UUID, org_id: str) -> int:
    '''用一条真实写入语句取 SQLite 的 RESERVED 写锁，返回命中的行数。

    事务的起始方式由驱动按连接的 isolation_level=IMMEDIATE 决定（见 app.core.db），
    业务代码不手写事务控制语句，也就没有「先看 session.in_transaction() 再决定是否加锁」
    这条依赖会话偶然状态的路径。这里直接对目标行发 no-op UPDATE
    （SET content_text = content_text）：它是本事务的第一条写语句，驱动在执行它之前
    开启写事务并取 RESERVED 锁，锁持到事务提交；命中行数只用于判存在。
    '''
    stmt = (
        update(OpsEventPlanDraft)
        .where(
            OpsEventPlanDraft.id == draft_id,
            OpsEventPlanDraft.org_id == org_id,
            OpsEventPlanDraft.deleted_at.is_(None),
        )
        # updated_at 显式写回自身：抑制 onupdate，锁语句不改任何列值，只取锁。
        .values(
            content_text=OpsEventPlanDraft.content_text,
            updated_at=OpsEventPlanDraft.updated_at,
        )
        .execution_options(synchronize_session=False)
    )
    try:
        return int(session.execute(stmt).rowcount or 0)
    except OperationalError as exc:
        if not is_busy_error(exc):
            raise
        session.rollback()
        raise WriteLockUnavailable('SQLite 写锁被占用，本次写入已放弃') from exc


def _lock_draft(session: Session, draft_id: uuid.UUID, org_id: str) -> OpsEventPlanDraft:
    '''先取写锁、再读状态：SQLite 用真实写入语句取 RESERVED 锁，PostgreSQL 用 FOR UPDATE。

    两条路径都在状态检查之前拿到锁，保证「状态检查 → 扣配额 → 建草稿」串行；
    全程不看 session.in_transaction()，因此不存在「事务已隐式开启导致加锁被跳过」的分支。
    锁顺序固定为「源草稿行 → outbox 行」：请求路径先锁草稿再插 outbox，worker 也先锁
    草稿再锁 outbox，统一顺序避免死锁。
    '''
    if session.get_bind().dialect.name == 'sqlite':
        try:
            locked = _acquire_sqlite_write_lock(session, draft_id, org_id)
        except WriteLockUnavailable as exc:
            raise ApiError(
                503,
                'DB_WRITE_LOCK_UNAVAILABLE',
                '数据库写锁被占用，本次请求已放弃，未产生任何写入',
                detail={'dialect': 'sqlite', 'retryable': True},
            ) from exc
        if locked == 0:
            raise ApiError(404, 'DRAFT_NOT_FOUND', '草稿不存在', detail={'draft_id': str(draft_id)})
    stmt = select(OpsEventPlanDraft).where(
        OpsEventPlanDraft.id == draft_id,
        OpsEventPlanDraft.org_id == org_id,
        OpsEventPlanDraft.deleted_at.is_(None),
    ).with_for_update()
    draft = session.execute(stmt).scalar_one_or_none()
    if draft is None:
        raise ApiError(404, 'DRAFT_NOT_FOUND', '草稿不存在', detail={'draft_id': str(draft_id)})
    return draft


def _parse_source_text(source_text: str) -> dict[str, Any]:
    '''入站文本的三重门禁：解析 → 一致性校验 → 章节区间定位（实现见 app.ops.source_gate）。

    只做判定，不重排字节：合法但非 canonical 的排版（缩进宽度、Tab、键序、\\u 转义、
    CRLF、首尾空白）一律照原样接受；畸形文本（重复顶层键 / 根非对象 / 非 UTF-8 / BOM /
    尾随内容 / 缺章节 / 区间重叠）在任何写入之前以 400 拒绝，绝不升级成 500。
    门禁通过即意味着五个章节各有唯一可定位区间，随后的原始字节区间替换不会因排版差异失败。
    '''
    content, _spans = gate_source_text(source_text)
    return content


def build_prompt_context(
    *,
    section: str,
    instruction: str,
    current_content: dict[str, Any],
    template_path: str | None = None,
    sub_schema: dict[str, Any] | None = None,
) -> tuple[str, dict[str, int]]:
    '''最小上下文：只有目标章节原文出网，其余顶层键的值一律替换为固定占位。

    发出去的草稿文本 = 目标章节原值 + 其余键（title/goal/另外 4 个章节）的键名与
    MASK 占位串（见 app.ops.prompt_redact）。模型看不到非目标章节的任何原文，也就
    没有内容可复述或泄露。

    脱敏在遮蔽之前、按字段逐个做（redact_json），不是在序列化字符串上做：计数覆盖
    整份草稿（便于核对命中了哪些字段），但出网文本里非目标键的原值已全部被遮蔽。
    '''
    # 默认模板路径跟着代码走，不依赖配置或环境变量。
    template = load_template(template_path or DEFAULT_PROMPT_PATH)
    sub = sub_schema if sub_schema is not None else subschema_for(section)
    # 逐字段脱敏（发生在序列化之前）：每个字符串值单独替换，计数覆盖全稿。
    redacted_content, counts = redact_json(current_content)
    # 遮蔽非目标键：先脱敏再遮蔽，保证任何路径下原值都不会进提示词。
    masked_content = mask_non_target_fields(redacted_content, section)
    # 进提示词前的序列化同样走 strict_dumps：值里若有非有限数，这里就 502，
    # 不会把 Infinity 文本塞进提示词或后续拼接结果。
    target_text = strict_dumps(masked_content.get(section), indent=2, sort_keys=True)
    current_draft_text = strict_dumps(masked_content, indent=2, sort_keys=True)
    clean_instruction, instruction_counts = redact_pii(sanitize_instruction(instruction))
    counts = merge_counts([counts, instruction_counts])
    # 所有进入提示词的值先做 unicode 转义：JSON 解析后语义不变，
    # 但渲染文本里不会出现可闭合数据区的字面串。
    instruction_value = '{"user_instruction": ' + _neutralize(clean_instruction) + '}'
    prompt = template.render(
        {
            'section': section,
            'section_label': SECTION_LABELS.get(section, section),
            # 指令作为独立 JSON 字段传入，不与模板正文拼接；模板标记不参与拼接。
            'instruction': instruction_value,
            'target_section': _neutralize(target_text, json_text=True),
            'current_draft_json': _neutralize(current_draft_text, json_text=True),
            'sub_schema': _neutralize(sub, json_text=True),
        }
    )
    return prompt, counts


def render_prompt(
    *,
    section: str,
    instruction: str,
    current_content: dict[str, Any],
    template_path: str | None = None,
    sub_schema: dict[str, Any] | None = None,
) -> str:
    return build_prompt_context(
        section=section,
        instruction=instruction,
        current_content=current_content,
        template_path=template_path,
        sub_schema=sub_schema,
    )[0]


def regenerate_section(
    *,
    session: Session,
    draft_id: uuid.UUID,
    section: str,
    instruction: str,
    gateway: ModelGateway,
    staff_id: str | None = None,
    org_id: str | None = None,
    site_id: str | None = None,
    template_path: str | None = None,
    sub_schema: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> RegenerateResult:
    '''分节重写：读原稿 → 只替换一个键 → 其余原样拷贝 → 新草稿入复核队列。

    输入 current_section 是 list（该章节的条目数组）；网关返回 {section: [...]}；
    拼接是整体替换该键的原始字节区间（splice_raw_text），不逐条合并。
    入站既有草稿的缩进宽度/键序/转义写法不要求是规范化字节：按原字节区间拼接即可，
    其余章节逐字节不变由 splice 的三道自检保证，不因排版差异返回 409。

    同一源草稿同一章节可以连续重写多版：每版各自落一条新草稿，parent_job_id 指向
    源稿并入复核队列，由复核人决定采用哪一版；这里不设「同章节唯一待复核版本」门禁，
    因此失败重试或并行改写不会撞上多余的 409。并发安全只靠行锁串行（状态判定、
    配额扣减、新草稿写入同一事务），锁内不做跨请求的存在性判断。
    '''
    settings = settings if settings is not None else get_settings()
    org = org_id or settings.default_org_id
    site = site_id or settings.default_site_id
    staff = staff_id or settings.default_staff_id
    # 第二道闸，不是死代码：HTTP 路径由路由参数的 SectionEnum 先拦（FastAPI 原生 422），
    # 这里守的是不经路由的内部调用方（后台任务、补偿脚本），保证直接调 service 也拿不到非法 section。
    if section not in SECTIONS:
        from app.core.errors import unknown_section

        raise unknown_section(section, list(SECTIONS))
    _validate_instruction(instruction)
    # 只读预检放在取锁之前：额度见底时不等行锁、不读草稿、不调模型，直接 429。
    # 它只负责「早退」；权威扣减仍是事务内的 _consume_or_429（见下方 quota = ...）。
    _precheck_quota_or_429(session, staff, settings.daily_limit)
    draft = _lock_draft(session, draft_id, org)
    _require_pending_review(draft)
    source_text = draft.content_text or canonical_text(dict(draft.content or {}))
    # 读入时的源稿指纹：拼接与写库之间源稿行可能被别的写路径改掉（管理后台、补偿脚本、
    # 或绕过本服务行锁的并发写），写库前重读一次并比对，必须与这里读到的完全一致。
    source_sha256 = hashlib.sha256(source_text.encode('utf-8')).hexdigest()
    # 入站既有草稿不做规范化：缩进宽度/键序/转义写法不同都按原字节切片拼接，
    # 不因排版差异报错（读路径不抛 CANONICAL_DRIFT）；只记录源稿是否已是规范化字节，
    # 供写路径决定要不要做整份 canonical 断言。
    # 结构校验先于扣配额与调模型：畸形 JSON 在这里 fail-closed，不产生任何部分写入。
    current_content = _parse_source_text(source_text)
    source_is_canonical = is_canonical(source_text)
    parent_job_id = draft.parent_job_id or draft.job_id
    sub = sub_schema if sub_schema is not None else subschema_for(section)
    prompt = render_prompt(
        section=section,
        instruction=instruction,
        current_content=current_content,
        template_path=template_path,
        sub_schema=sub,
    )
    # 事务内扣减：配额行、新草稿、任务、outbox 由下方唯一一次 session.commit() 一起提交，
    # 任何一步失败都整体回滚（预检之后额度被抢走时，这里返回 allowed=False 同样回滚）。
    quota = _consume_or_429(session, staff, settings.daily_limit)
    try:
        # _generate_valid_section 返回 payload[section]，即已解包的章节值（list）。
        section_value = _generate_valid_section(
            session=session, gateway=gateway, section=section, prompt=prompt, sub=sub,
            current_section=current_content.get(section), org=org, site=site,
            staff=staff, parent_job_id=parent_job_id,
        )
        try:
            # 字节拼接：只替换目标章节的值区间，其余字节由 raw 直接搬运。
            new_content_text = splice_raw_text(source_text.encode('utf-8'), section, section_value)
        except SpliceVerificationFailed as exc:
            # 拼接自检未过（其余章节字节变化 / 非幂等）：fail-closed，不写新草稿。
            raise ApiError(
                500,
                'SPLICE_VERIFICATION_FAILED',
                '拼接自检未通过，已拒绝写入新草稿',
                detail={'code': exc.code},
            ) from exc
        except JsonSpanError as exc:
            # 门禁已保证区间可定位；走到这里说明文本在门禁之后被改写。
            # 仍按 400 拒绝（不是服务端错误），不创建新草稿、不扣配额生效、事务回滚。
            raise ApiError(
                400,
                'UNPARSEABLE_SOURCE_DOCUMENT',
                '源稿章节区间无法定位，已拒绝写入',
                detail={'code': exc.code},
            ) from exc
        # canonical 在这里只是不变量断言：拼接产物仍须等于规范化序列化。
        # 源于规范化字节时，拼接产物也必须仍是规范化字节；源稿是既有非规范排版时
        # 保留源排版，整份重建会改掉其余章节的字节，因此不做这条断言（改由 splice 自检）。
        if source_is_canonical:
            assert_canonical(new_content_text)
        new_content = json.loads(new_content_text)
        # 未变更章节的字节保形判据：拼接后逐章节比对源稿与拼接后新稿的原始字节区间，
        # 不等即 fail-closed（此处再断言一次，与 splice 内部自检互为独立实现）。
        try:
            # 返回 {未变更章节: 拼接后字节 sha256}，与源稿切片逐字节比对过才给值。
            kept_byte_hashes = compare_unchanged_sections(
                source_text.encode('utf-8'), new_content_text.encode('utf-8'), section
            )
        except SpliceVerificationFailed as exc:
            raise ApiError(
                500,
                'SPLICE_VERIFICATION_FAILED',
                '拼接自检未通过，已拒绝写入新草稿',
                detail={'code': exc.code},
            ) from exc
        kept = unchanged_sections(current_content, new_content)
        new_draft, job, outbox = _persist_new_draft(
            session=session, draft=draft, current_content=current_content,
            new_content=new_content, new_content_text=new_content_text,
            section=section, instruction=instruction, parent_job_id=parent_job_id,
            staff=staff, org=org, site=site, require_canonical=source_is_canonical,
            expected_source_sha256=source_sha256,
        )
        session.commit()
    except ModelOutputRejected:
        # 越界输出已单独记录 failed 任务（_generate_valid_section 内提交），不再回滚。
        raise
    except Exception:
        # 状态门禁/配额/草稿/outbox 同生共死：任一步失败整体回滚。
        session.rollback()
        raise
    return RegenerateResult(
        draft_id=str(new_draft.id),
        job_id=str(job.id),
        parent_job_id=str(parent_job_id) if parent_job_id else '',
        parent_draft_id=str(draft.id),
        section=section,
        content=new_content,
        unchanged_sections=kept,
        section_hashes=section_hashes(new_content),
        section_byte_hashes={
            # 未变更章节取自上一步的逐字节比对结果，目标章节单独对拼接后文本取哈希。
            name: kept_byte_hashes.get(name)
            or section_byte_sha256(new_content_text.encode('utf-8'), name)
            for name in SECTIONS
        },
        outbox_id=str(outbox.id),
        quota=quota,
    )


def _validate_instruction(instruction: str) -> None:
    '''按 Unicode 码点校验：超长/空串直接 422；不截断，避免切开多字节字符或转义序列。'''
    try:
        sanitize_instruction(instruction)
    except InstructionError as exc:
        raise ApiError(
            422,
            exc.code,
            exc.message,
            detail=[
                {
                    'loc': ['body', 'instruction'],
                    'msg': exc.message,
                    'type': 'value_error',
                }
            ],
        ) from exc


def _require_pending_review(draft: OpsEventPlanDraft) -> None:
    if draft.status != ALLOWED_STATUS:
        raise ApiError(
            409,
            'DRAFT_NOT_PENDING_REVIEW',
            '源草稿当前状态不允许分节重写',
            detail={'current_status': draft.status, 'required_status': ALLOWED_STATUS},
        )


def _quota_exceeded(quota: QuotaDecision) -> ApiError:
    '''429 错误体只在这里构造一次：预检与事务内扣减返回完全相同的响应。'''
    return ApiError(
        429,
        'QUOTA_EXCEEDED',
        '今日生成次数已达上限',
        detail={'used': quota.used, 'limit': quota.limit, 'reset_at': quota.reset_at},
        extra={'retry_after': quota.retry_after},
    )


def _precheck_quota_or_429(session: Session, staff: str, limit: int) -> None:
    '''只读预检：额度见底时在取锁/调模型之前就 429（不写库、不建配额行）。

    预检与扣减之间额度可能被并发请求抢走；因此这里通过之后仍由 consume 在业务
    事务内做原子判定，抢不到时整个事务回滚并返回同样的 429，不会超发。
    '''
    decision = peek(session, staff, limit)
    if not decision.allowed:
        raise _quota_exceeded(decision)


def _consume_or_429(session: Session, staff: str, limit: int) -> QuotaDecision:
    '''事务内原子扣减：与草稿/任务/outbox 同一次提交，失败整体回滚。'''
    quota = consume(session, staff, limit)
    if not quota.allowed:
        raise _quota_exceeded(quota)
    return quota


def _generate_valid_section(
    *,
    session: Session,
    gateway: ModelGateway,
    section: str,
    prompt: str,
    sub: dict[str, Any],
    current_section: Any,
    org: str,
    site: str,
    staff: str,
    parent_job_id: Any,
) -> Any:
    raw_output = gateway.generate_section(
        feature_code=FEATURE_CODE,
        schema_id=SCHEMA_ID,
        section=section,
        prompt=prompt,
        sub_schema=sub,
        current_section=current_section,
    )
    payload = parse_model_output(raw_output)
    offending = sorted(key for key in payload if key != section)
    if offending or section not in payload:
        failed_job = OpsJob(
            org_id=org,
            site_id=site,
            created_by=staff,
            staff_id=staff,
            feature_code=FEATURE_CODE,
            status='failed',
            parent_job_id=parent_job_id,
            error_message=('模型输出越界，已丢弃：' + ','.join(offending or ['missing:' + section]))[:500],
        )
        session.add(failed_job)
        session.commit()
        raise ModelOutputRejected(section=section, offending=offending, job_id=str(failed_job.id))
    if payload[section] is None:
        # 模型给了 null：明确 422，不让 None 进入拼接与写库。
        raise ApiError(
            422,
            'SECTION_NOT_NULLABLE',
            '目标章节值不能为 null',
            detail={'section': section},
        )
    # 用抽取工具产出的自包含子 Schema 校验模型输出：不合法值绝不拼进新稿。
    errors = validate_section(extract(section), payload[section])
    if errors:
        raise ApiError(
            502,
            'MODEL_OUTPUT_INVALID',
            '模型输出不符合该章节的子 Schema，整份输出已丢弃',
            detail={'section': section, 'path': errors[0]['path'], 'errors': errors},
        )
    return payload[section]


def _new_draft_row(
    draft: OpsEventPlanDraft,
    job: OpsJob,
    new_content: dict[str, Any],
    section: str,
    instruction: str,
    parent_job_id: Any,
    staff: str,
    org: str,
    site: str,
) -> OpsEventPlanDraft:
    return OpsEventPlanDraft(
        org_id=org, site_id=site, created_by=staff, job_id=job.id,
        parent_job_id=parent_job_id, parent_draft_id=draft.id,
        status='pending_review', title=draft.title, content=new_content,
        instruction=sanitize_instruction(instruction),
        regenerated_sections=[section],
        section_versions={section: {
            'source_draft_id': str(draft.id),
            'source_sha256': section_hashes(draft.content)[section],
            'new_sha256': section_hashes(new_content)[section],
            'instruction': sanitize_instruction(instruction),
            'regenerated_at': _now().isoformat(),
        }},
    )


def _new_outbox_row(
    new_draft: OpsEventPlanDraft,
    job: OpsJob,
    draft: OpsEventPlanDraft,
    section: str,
    new_content: dict[str, Any],
    staff: str,
    org: str,
    site: str,
) -> ReviewOutbox:
    return ReviewOutbox(
        org_id=org, site_id=site, created_by=staff, draft_id=new_draft.id,
        job_payload={
            'draft_id': str(new_draft.id), 'job_id': str(job.id),
            'parent_job_id': str(job.parent_job_id) if job.parent_job_id else None,
            'parent_draft_id': str(draft.id), 'section': section,
            'content': new_content, 'review_level': 'L1',
        },
    )


def _source_text_of_row(content_text: str | None, content: Any) -> str:
    '''源稿行当前的原文文本：与 regenerate_section 读入时的取法完全一致。'''
    if content_text is not None:
        return content_text
    return canonical_text(dict(content or {}))


def _assert_source_unchanged(
    session: Session, draft: OpsEventPlanDraft, expected_sha256: str,
) -> None:
    '''写库前重读源稿行，content_text 的 sha256 必须与本次读入时相同。

    为什么不是多余的：行锁只约束「同样走本服务加锁路径」的写者；管理后台/补偿脚本/
    其他服务直接改库时，长模型调用期间源稿内容可能已经变了，此时把基于旧内容的拼接
    结果落库会生成一份「父稿已不同」的草稿。这里按内容哈希 fail-closed：

    - 直接查列（不取 ORM 实例），绕过 identity map 里读入时的旧值；
    - 不一致抛 409 SOURCE_CHANGED_SINCE_READ，响应只给 before/after 的 sha256 前 16 位；
    - 调用方在同一事务里回滚，新草稿/任务/outbox/配额一起撤销。
    '''
    row = session.execute(
        select(OpsEventPlanDraft.content_text, OpsEventPlanDraft.content).where(
            OpsEventPlanDraft.id == draft.id,
            OpsEventPlanDraft.org_id == draft.org_id,
        )
    ).first()
    if row is None:
        raise ApiError(
            409,
            'SOURCE_CHANGED_SINCE_READ',
            '源稿行在读取后已不存在，本次重写已整笔回滚',
            detail={'reason': 'source_row_missing', 'draft_id': str(draft.id)},
        )
    current_text = _source_text_of_row(row[0], row[1])
    current_sha256 = hashlib.sha256(current_text.encode('utf-8')).hexdigest()
    if current_sha256 != expected_sha256:
        raise ApiError(
            409,
            'SOURCE_CHANGED_SINCE_READ',
            '源稿内容在读取后被修改，本次重写已整笔回滚，未写入新草稿',
            detail={
                'before_sha256': expected_sha256[:16],
                'after_sha256': current_sha256[:16],
                'draft_id': str(draft.id),
            },
        )


def _persist_new_draft(
    *, session: Session, draft: OpsEventPlanDraft, current_content: dict[str, Any],
    new_content: dict[str, Any], new_content_text: str, section: str, instruction: str, parent_job_id: Any,
    staff: str, org: str, site: str, expected_source_sha256: str,
    require_canonical: bool = True,
) -> tuple[OpsEventPlanDraft, OpsJob, ReviewOutbox]:
    # 由唯一写入口落库：只有本服务自己生成的新草稿才要求整份 canonical 字节；
    # 源于既有非规范排版的拼接产物保留源字节，改由章节级（splice 自检）保证不串章节。
    # 写库前先重读源稿行：内容在读取/拼接期间被改写则整笔拒绝（409），绝不把
    # 基于旧内容的拼接结果悄悄落库。
    _assert_source_unchanged(session, draft, expected_source_sha256)
    new_content = json.loads(new_content_text)
    job = OpsJob(org_id=org, site_id=site, created_by=staff, staff_id=staff,
                 feature_code=FEATURE_CODE, status='pending_review', parent_job_id=parent_job_id)
    session.add(job)
    session.flush()
    new_draft = _new_draft_row(draft, job, new_content, section, instruction, parent_job_id, staff, org, site)
    session.add(new_draft)
    persist_content(session, new_draft, new_content_text, require_canonical=require_canonical)
    outbox = _new_outbox_row(new_draft, job, draft, section, new_content, staff, org, site)
    session.add(outbox)
    session.flush()
    job.draft_id = new_draft.id
    return new_draft, job, outbox
