'''分节重写限流：同一 operator_id 滑动窗口 20 次/分钟、100 次/小时。

两条后端共用同一套判定（`RateLimiter`）：
- `MemoryRateLimitStore`：进程内精确滑动窗口，只保留每个 operator_id 最近一小时内的
  调用时刻，key 数超过 LRU 上限时淘汰最久未用的 key；单实例部署与离线自测的默认后端。
- `RedisRateLimitStore`：多实例部署用 INCR + EXPIRE 的分钟/小时计数桶，所有实例共享同一计数；
  Redis 不可用（未安装客户端、连接失败）时自动退回进程内后端，不阻断请求。

两个窗口按「分钟先、小时后」判定：任一个超限即拒绝，Retry-After 取该窗口的剩余秒数
（向上取整、至少 1 秒）。时间只从注入的 clock 取，测试传固定时钟即可确定性复算，不用 sleep。
'''
from __future__ import annotations

import math
import os
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Protocol

MINUTE_SECONDS = 60
HOUR_SECONDS = 3600
DEFAULT_MINUTE_LIMIT = 20
DEFAULT_HOUR_LIMIT = 100
# 进程内后端最多记多少个 operator_id：超过后按最久未用淘汰，内存不随请求数无限增长。
DEFAULT_MAX_KEYS = 4096
REDIS_URL_ENV = 'RATE_LIMIT_REDIS_URL'


@dataclass(frozen=True)
class RateLimitDecision:
    '''一次限流判定：allowed=False 时 retry_after 是建议的 Retry-After 秒数。'''

    allowed: bool
    limit: int
    window_seconds: int
    used: int
    retry_after: int = 0


class RateLimitStore(Protocol):
    def reserve(self, key: str, now: float, window_seconds: int, limit: int) -> tuple[bool, int, int]:
        '''在窗口内占一个名额，返回 (是否放行, 窗口内已用次数, 超限时距可再用的秒数)。'''
        ...


class MemoryRateLimitStore:
    '''进程内精确滑动窗口：每个 key 存一个单调递增的时间戳队列。

    判定用「窗口内实际条数」而不是固定桶计数：窗口边界滑动时旧记录自然过期，
    不存在固定窗口在边界处把两倍上限放进来的问题。
    '''

    def __init__(self, max_keys: int = DEFAULT_MAX_KEYS) -> None:
        self.max_keys = max_keys
        self._events: OrderedDict[str, Deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def reserve(self, key: str, now: float, window_seconds: int, limit: int) -> tuple[bool, int, int]:
        # 分钟窗口与小时窗口各用一个队列：同一个 operator_id 的两条窗口不能互相挤占。
        name = f'{key}:{window_seconds}'
        with self._lock:
            events = self._events.get(name)
            if events is None:
                events = deque()
                if len(self._events) >= self.max_keys:
                    # 有界：先淘汰最久未用的 key，再写入新 key。
                    self._events.popitem(last=False)
                self._events[name] = events
            horizon = now - window_seconds
            while events and events[0] <= horizon:
                events.popleft()
            used = len(events)
            if used >= limit:
                retry_after = max(1, math.ceil(events[0] + window_seconds - now))
                self._events.move_to_end(name)
                return False, used, retry_after
            events.append(now)
            self._events.move_to_end(name)
            return True, used + 1, 0

    def size(self) -> int:
        '''当前记录的 key 数：测试用它证明容量有界。'''
        with self._lock:
            return len(self._events)


class RedisRateLimitStore:
    '''多实例共享的分钟/小时计数桶：INCR 占名额，首次写入时 EXPIRE 整窗过期。

    与进程内后端的差别只在窗口形状：这里是固定计数桶（边界处最多多放一个窗口的量），
    换来的是跨实例共享同一计数、且不需要在 Redis 里存每次调用明细。超限的请求会把自己
    加的那一次 DECR 回去，拒绝流量不会把桶长期顶满。
    '''

    def __init__(self, url: str, *, prefix: str = 'ops:ratelimit', client: Any = None) -> None:
        self.prefix = prefix
        if client is not None:
            self._client = client
            return
        import redis  # 延迟导入：没装 redis 客户端时由调用方退回进程内后端

        self._client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=0.5)
        self._client.ping()

    def reserve(self, key: str, now: float, window_seconds: int, limit: int) -> tuple[bool, int, int]:
        bucket = int(now // window_seconds)
        name = self.prefix + ':' + key + ':' + str(window_seconds) + ':' + str(bucket)
        count = int(self._client.incr(name))
        if count == 1:
            self._client.expire(name, window_seconds + 1)
        if count > limit:
            self._client.decr(name)
            boundary = (bucket + 1) * window_seconds
            return False, count - 1, max(1, math.ceil(boundary - now))
        return True, count, 0


class RateLimiter:
    '''按 operator_id 的固定上限滑动窗口：分钟窗口先判，再判小时窗口。

    clock 可注入：测试用固定时钟复算窗口滑动，不依赖真实时间与 sleep。
    '''

    def __init__(
        self,
        *,
        minute_limit: int = DEFAULT_MINUTE_LIMIT,
        hour_limit: int = DEFAULT_HOUR_LIMIT,
        store: RateLimitStore | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.windows = ((MINUTE_SECONDS, minute_limit), (HOUR_SECONDS, hour_limit))
        self.store: RateLimitStore = store if store is not None else MemoryRateLimitStore()
        self.clock = clock or time.time

    def check(self, operator_id: str, now: float | None = None) -> RateLimitDecision:
        moment = self.clock() if now is None else now
        used = 0
        limit = self.windows[0][1]
        for window_seconds, window_limit in self.windows:
            allowed, window_used, retry_after = self.store.reserve(operator_id, moment, window_seconds, window_limit)
            if not allowed:
                return RateLimitDecision(
                    allowed=False,
                    limit=window_limit,
                    window_seconds=window_seconds,
                    used=window_used,
                    retry_after=max(1, int(retry_after)),
                )
            used, limit = window_used, window_limit
        return RateLimitDecision(allowed=True, limit=limit, window_seconds=self.windows[-1][0], used=used)


def build_rate_limiter(
    *,
    minute_limit: int | None = None,
    hour_limit: int | None = None,
    clock: Callable[[], float] | None = None,
) -> RateLimiter:
    '''应用启动时装配：配了 RATE_LIMIT_REDIS_URL 且连得上就用 Redis，否则进程内窗口。'''
    minute = minute_limit if minute_limit is not None else int(os.environ.get('RATE_LIMIT_MINUTE', DEFAULT_MINUTE_LIMIT))
    hour = hour_limit if hour_limit is not None else int(os.environ.get('RATE_LIMIT_HOUR', DEFAULT_HOUR_LIMIT))
    store: RateLimitStore | None = None
    url = os.environ.get(REDIS_URL_ENV, '').strip()
    if url:
        try:
            store = RedisRateLimitStore(url)
        except Exception:
            # 未安装客户端/连接失败：退回进程内窗口，只影响多实例共享，不放行也不阻断。
            store = None
    return RateLimiter(minute_limit=minute, hour_limit=hour, store=store, clock=clock)