'''写锁原语：SQLite 的事务类型由驱动按连接参数决定，冲突显式失败，不静默重试。

为什么不在业务代码里手写事务控制语句：认证等前置查询之后 Session 已进入事务（autobegin），
任何「先看会话状态位再决定要不要开写事务」的写法都可能被跳过，写锁实际没拿到；
手写的控制语句还会与连接池的 reset 时机互相打架，造成锁竞争与误报 busy。
这里改为在连接级声明事务类型（见 app.core.db 的 isolation_level），再由目标行上一条
no-op 写入语句触发真正的写事务：锁在状态检查之前拿到，与「会话是否已隐式开启」无关。
'''
from __future__ import annotations

BUSY_MARKERS = ('database is locked', 'database table is locked')


class WriteLockUnavailable(RuntimeError):
    '''写锁没抢到（SQLite BUSY）：调用方必须 fail-closed，不得静默重试或继续写。'''

    def __init__(self, message: str, *, dialect: str = 'sqlite') -> None:
        super().__init__(message)
        self.dialect = dialect


def is_busy_error(exc: BaseException) -> bool:
    '''识别驱动层写冲突；SQLAlchemy 把原始 sqlite3 错误包在 orig 上。'''
    cause = getattr(exc, 'orig', exc)
    message = str(cause).lower()
    return any(marker in message for marker in BUSY_MARKERS)
