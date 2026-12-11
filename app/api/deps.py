'''请求上下文依赖：签名身份校验，不接受任何未签名的身份声明。

三个头必须同时出现并互相自洽：
- X-Operator-Id        操作人 id，格式 `^[a-z0-9_]{3,32}$`；
- X-Operator-Timestamp unix 秒，必须落在 ±120s 窗口内（窗口由服务端时钟判定）；
- X-Operator-Signature hex(HMAC-SHA256(secret, f"{operator_id}\n{ts}\n{METHOD}\n{path}\n{sha256(body)}"))。

判定顺序（前者优先，全部无副作用，重放判定以数据库为准）：
1) 头缺失 / 格式非法 → 401 OPERATOR_NOT_AUTHENTICATED；
2) 时间戳超窗 → 401 OPERATOR_TIMESTAMP_OUT_OF_WINDOW；
3) 签名不匹配 / 同一签名第二次出现 → 401 SIGNATURE_INVALID；
4) 操作人不在 operators 表或 active=false → 403 OPERATOR_FORBIDDEN。

时间戳只能由客户端「提供」，是否在窗口内由服务端用自己的时钟判定；窗口 = 可接受的时钟偏差，
不是重放空间：窗口内同一签名仍会撞 ops_signature_nonce 的唯一约束。

重放判定落库（先写后判）：ops_signature_nonce.signature 为主键，一条 INSERT ... ON CONFLICT
DO NOTHING 的 rowcount 决定胜负，多实例并发也只有一个能赢；进程内 LRU 只是有界一级缓存
（MAX_ENTRIES=4096，超限淘汰），不承担裁决。

没有「只凭 X-Operator-Id 就通过」的分支：默认配置即强制签名。
审计与任务记录一律写校验通过的 operator_id，不写原始请求头。
'''
from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.canonical import canonical_path
from app.core.config import get_settings
from app.core.errors import ApiError
from app.models.operator import Operator
from app.models.signature_nonce import OpsSignatureNonce

OPERATOR_ID_PATTERN = re.compile(r'^[a-z0-9_]{3,32}$')
SIGNATURE_PATTERN = re.compile(r'^[0-9a-f]{64}$')
TIMESTAMP_PATTERN = re.compile(r'^\d{10}$')


def signing_payload(operator_id: str, timestamp: str, method: str, path: str, body: bytes) -> bytes:
    body_hash = hashlib.sha256(body or b'').hexdigest()
    return ('\n'.join([operator_id, str(timestamp), method.upper(), path, body_hash])).encode('utf-8')


def sign_request(secret: str, operator_id: str, timestamp: str, method: str, path: str, body: bytes) -> str:
    payload = signing_payload(operator_id, timestamp, method, path, body)
    return hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()


MAX_ENTRIES = 4096


class ReplayGuard:
    '''一级缓存：窗口内已用签名，容量有界（MAX_ENTRIES），超限先清过期再按写入序淘汰。

    真正的重放裁决在数据库（先写后判），本类只减少重复查库；命中即拒绝。'''

    def __init__(self, window_seconds: int = 120, max_entries: int = MAX_ENTRIES) -> None:
        self.window_seconds = window_seconds
        self.max_entries = max_entries
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def accept(self, signature: str, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        with self._lock:
            if signature in self._seen:
                return False
            if len(self._seen) >= self.max_entries:
                horizon = current - self.window_seconds
                self._seen = {sig: ts for sig, ts in self._seen.items() if ts >= horizon}
                while len(self._seen) >= self.max_entries:
                    self._seen.pop(next(iter(self._seen)))
            self._seen[signature] = current
            return True


def _canonical_path(request: Request) -> str:
    # 服务端取 ASGI 的 path（不含 query），交给协议层的 canonical_path。
    return canonical_path(request.url.path)


def _claim_signature(session: Session, signature: str, operator_id: str, now: float, window_seconds: int) -> bool:
    '''先写后判：一条 INSERT ... ON CONFLICT DO NOTHING 决定胜负，没拿到返回行即重放。

    没有 SELECT-then-INSERT 的检查窗口：并发请求同时到达时，数据库唯一约束只有一个能插入成功，
    另一条不返回任何行。SQLite 与 PostgreSQL 走各自的 dialect insert，语义一致。

    判定用 RETURNING 而不是 rowcount：psycopg 3 在不带 RETURNING 的 INSERT 上回报
    rowcount=-1（驱动不回报受影响行数），拿 rowcount==1 判定会把每次请求都当成重放。
    RETURNING 有行 = 插入成功，无行 = 撞唯一约束，两种驱动、两种方言语义一致。'''
    values = {
        'signature': signature,
        'operator_id': operator_id,
        'seen_at': datetime.fromtimestamp(now, tz=timezone.utc),
    }
    dialect = session.get_bind().dialect.name
    if dialect == 'postgresql':
        stmt = pg_insert(OpsSignatureNonce).values(**values).on_conflict_do_nothing(
            index_elements=['signature']
        ).returning(OpsSignatureNonce.signature)
    else:
        stmt = sqlite_insert(OpsSignatureNonce).values(**values).on_conflict_do_nothing(
            index_elements=['signature']
        ).returning(OpsSignatureNonce.signature)
    won = session.execute(stmt).scalar_one_or_none() is not None
    if won:
        # 惰性清理：只在本进程成功占用签名后顺手删窗口外旧行，避免并发 DELETE 抢锁。
        session.execute(
            delete(OpsSignatureNonce).where(
                OpsSignatureNonce.seen_at < datetime.fromtimestamp(now - window_seconds, tz=timezone.utc)
            )
        )
    session.commit()
    return won


def _unauthorized(code: str, message: str, detail: dict) -> ApiError:
    return ApiError(401, code, message, detail=detail)


def resolve_operator_secret(settings, session: Session, operator_id: str) -> str:
    '''按 operator_id 解析密钥：映射缺失 → 401；不在 operators 表或已停用 → 403。'''
    secret = settings.operator_secrets.get(operator_id)
    if not secret:
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '请求签名与请求内容不匹配',
            {'operator_id': operator_id, 'reason': 'unknown_operator'},
        )
    stmt = select(Operator).where(
        Operator.operator_id == operator_id,
        Operator.deleted_at.is_(None),
    )
    operator = session.execute(stmt).scalar_one_or_none()
    if operator is None or not operator.active:
        raise ApiError(
            403,
            'OPERATOR_FORBIDDEN',
            '操作人不存在或已停用',
            detail={'operator_id': operator_id},
        )
    return secret

def authenticate_operator(request: Request, session: Session) -> str:
    settings = getattr(request.app.state, 'settings', None) or get_settings()
    operator_id = request.headers.get(settings.operator_header, '').strip()
    if not operator_id or not OPERATOR_ID_PATTERN.match(operator_id):
        raise _unauthorized(
            'OPERATOR_NOT_AUTHENTICATED',
            '缺少操作人身份凭证或格式不合法',
            {'header': settings.operator_header, 'pattern': OPERATOR_ID_PATTERN.pattern},
        )

    signature = request.headers.get(settings.signature_header, '').strip().lower()
    if not SIGNATURE_PATTERN.match(signature):
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '缺少请求签名或签名格式不合法（本接口不接受未签名的身份声明）',
            {'header': settings.signature_header, 'pattern': SIGNATURE_PATTERN.pattern},
        )

    raw_timestamp = request.headers.get(settings.timestamp_header, '').strip()
    if not TIMESTAMP_PATTERN.match(raw_timestamp):
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '缺少请求时间戳或格式不合法',
            {'header': settings.timestamp_header, 'pattern': TIMESTAMP_PATTERN.pattern},
        )

    timestamp = int(raw_timestamp)
    now = time.time()
    skew = now - timestamp
    if abs(skew) > settings.signature_window_seconds:
        raise _unauthorized(
            'OPERATOR_TIMESTAMP_OUT_OF_WINDOW',
            '请求时间戳超出允许的时间窗口',
            {'skew_seconds': round(skew, 3), 'window_seconds': settings.signature_window_seconds},
        )

    body = getattr(request, '_body', None) or b''
    # 每个操作人用自己的密钥校验；先查映射与 operators 表，再比对签名。
    secret = resolve_operator_secret(settings, session, operator_id)
    expected = sign_request(
        secret, operator_id, raw_timestamp, request.method, _canonical_path(request), body
    )
    if not hmac.compare_digest(expected, signature):
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '请求签名与请求内容不匹配',
            {'operator_id': operator_id, 'method': request.method, 'path': _canonical_path(request)},
        )

    guard: ReplayGuard | None = getattr(request.app.state, 'signature_guard', None)
    if guard is None:
        # 容错：非 lifespan 启动（如直接构造的测试客户端）时按需挂一个守卫对象。
        guard = ReplayGuard(settings.signature_window_seconds)
        request.app.state.signature_guard = guard
    if not guard.accept(signature, now):
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '请求签名已被使用（重放被拒绝）',
            {'operator_id': operator_id, 'window_seconds': settings.signature_window_seconds},
        )

    # 二级校验落库：跨实例共享同一张已用签名表，唯一约束冲突即重放。
    if not _claim_signature(session, signature, operator_id, now, settings.signature_window_seconds):
        raise _unauthorized(
            'SIGNATURE_INVALID',
            '请求签名已被使用（跨实例重放被拒绝）',
            {
                'operator_id': operator_id,
                'window_seconds': settings.signature_window_seconds,
                'replay_scope': 'database',
            },
        )

    return operator_id
