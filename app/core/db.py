'''SQLAlchemy 2 引擎与会话：离线自测用 SQLite，集成自测用 PostgreSQL 16，两边共用同一套模型。

SQLite 路径的并发口径（离线/单进程场景）：
- 事务类型由连接参数 isolation_level='IMMEDIATE' 交给 sqlite3 驱动决定，业务代码不手写
  事务控制语句，也就不存在「手写控制语句与连接池重置时机互相打架」的问题；
- 连接建立后统一置 journal_mode=WAL 与 busy_timeout，默认 5s 等锁上限；
- 等锁超时由 sqlite3 抛 "database is locked"，上层映射为 503 DB_WRITE_LOCK_UNAVAILABLE，
  不静默重试（见 app.core.db_lock / app.ops.service）。

PostgreSQL 路径不做任何方言特调：行锁用 SELECT ... FOR UPDATE，事务边界由 SQLAlchemy 管理。
'''
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings

_engines: dict[str, Engine] = {}

# 默认等锁上限（毫秒）：与 sqlite_timeout 取更小者，用例可用更小的值复现写冲突路径。
SQLITE_BUSY_TIMEOUT_MS = 5000


def _sqlite_on_connect(busy_timeout_ms: int):
    '''连接建立后统一设置 WAL 与等锁上限；每条新连接执行一次，不改表数据。'''

    def apply(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA busy_timeout=' + str(busy_timeout_ms))
        finally:
            cursor.close()

    return apply


def build_engine(
    url: str,
    *,
    sqlite_timeout: float = 30.0,
    sqlite_busy_ms: int = SQLITE_BUSY_TIMEOUT_MS,
) -> Engine:
    if url.startswith('sqlite'):
        # 事务起始语句由驱动按 isolation_level 发出：不做「先查会话状态再决定加锁」的分支。
        args = {
            'check_same_thread': False,
            'timeout': sqlite_timeout,
            'isolation_level': 'IMMEDIATE',
        }
        busy_ms = max(1, min(sqlite_busy_ms, int(sqlite_timeout * 1000)))
        if url in ('sqlite://', 'sqlite:///') or ':memory:' in url:
            # 内存库：全进程共享同一连接，才能让多个会话看到同一份数据。
            engine = create_engine(url, future=True, connect_args=args, poolclass=StaticPool)
        else:
            # 文件库：每个会话独立连接，允许并发事务；写入按 SQLite 自身的锁串行化。
            # timeout 是驱动层等锁上限（不做业务重试）；取不到锁即由调用方显式失败。
            engine = create_engine(url, future=True, connect_args=args)
        event.listen(engine, 'connect', _sqlite_on_connect(busy_ms))
        return engine
    return create_engine(url, future=True, pool_pre_ping=True)


def get_engine(url: str | None = None) -> Engine:
    key = url or get_settings().database_url
    if key not in _engines:
        _engines[key] = build_engine(key)
    return _engines[key]


def get_sessionmaker(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False, future=True)


def get_session(request: Request, url: str | None = None) -> Iterator[Session]:
    '''FastAPI 依赖：每个请求一个会话，请求结束关闭。

    数据库地址优先取 create_app 注入的 app.state.settings，避免离线演示依赖 secret 环境变量。
    '''
    if url is None:
        settings = getattr(request.app.state, 'settings', None)
        if settings is not None:
            url = settings.database_url
    factory = get_sessionmaker(url)
    session = factory()
    try:
        yield session
    finally:
        session.close()
