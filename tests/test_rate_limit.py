# 限流：同一 operator_id 20 次/分钟、100 次/小时；超限 429 RATE_LIMITED + Retry-After。
# 时间全部注入固定时钟，不 sleep、不依赖真实时间。
from __future__ import annotations

from dataclasses import replace

from app.api.rate_limit import MemoryRateLimitStore, RateLimiter
from tests.conftest import draft_path

INSTRUCTION = {'instruction': '议程压缩到 2 小时'}


class FakeClock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _post(client, draft) -> object:
    return client.post(draft_path(draft.id, 'agenda'), json=INSTRUCTION)


def _twenty_ok(client, draft_factory) -> None:
    for _ in range(20):
        resp = _post(client, draft_factory(status='pending_review'))
        assert resp.status_code == 202, resp.text


def test_regenerate_rate_limited_after_20_per_minute(client, draft_factory, app_state, monkeypatch):
    app_state.settings = replace(app_state.settings, daily_limit=1000)
    clock = FakeClock(1000.0)
    app_state.rate_limiter = RateLimiter(clock=clock)
    calls = {'count': 0}
    original = app_state.model_gateway.generate_section

    def counting_generate_section(**kwargs):
        calls['count'] += 1
        return original(**kwargs)

    monkeypatch.setattr(app_state.model_gateway, 'generate_section', counting_generate_section)
    _twenty_ok(client, draft_factory)
    assert calls['count'] == 20
    resp = _post(client, draft_factory(status='pending_review'))
    assert resp.status_code == 429, resp.text
    body = resp.json()
    assert body['code'] == 'RATE_LIMITED'
    assert body['detail'] == {'limit': 20, 'window_seconds': 60, 'used': 20, 'scope': 'operator'}
    # 第 21 次在调模型之前就被拒绝：模型调用次数没有增加。
    assert calls['count'] == 20


def test_rate_limit_retry_after_header(client, draft_factory, app_state):
    app_state.settings = replace(app_state.settings, daily_limit=1000)
    clock = FakeClock(1000.0)
    app_state.rate_limiter = RateLimiter(clock=clock)
    _twenty_ok(client, draft_factory)
    clock.advance(12.5)
    resp = _post(client, draft_factory(status='pending_review'))
    assert resp.status_code == 429, resp.text
    retry_after = resp.headers.get('Retry-After')
    assert retry_after is not None and retry_after.isdigit()
    # 最早一次在 1000.0，60s 窗口到 1060.0；1012.5 时还剩 47.5s，向上取整 48。
    assert int(retry_after) == 48
    assert resp.json()['retry_after'] == 48


def test_rate_limit_window_slides():
    clock = FakeClock(1000.0)
    store = MemoryRateLimitStore()
    limiter = RateLimiter(clock=clock, store=store)
    for _ in range(20):
        assert limiter.check('ops_demo').allowed
    denied = limiter.check('ops_demo')
    assert denied.allowed is False
    assert denied.window_seconds == 60
    assert denied.retry_after == 60
    # 窗口是滑动的：59.5s 时旧记录仍在窗口内，拒绝；满 60s 后同一批记录滑出，放行。
    clock.advance(59.5)
    assert limiter.check('ops_demo').allowed is False
    clock.advance(0.5)
    assert limiter.check('ops_demo').allowed is True
    assert store.size() == 2  # 分钟窗口与小时窗口各一个队列


def test_rate_limit_hour_window_also_slides():
    clock = FakeClock(2000.0)
    limiter = RateLimiter(clock=clock)
    # 每 30s 一次、共 100 次：任何一分钟窗口内最多 3 次（不会先撞分钟上限），
    # 100 次恰好全部落在同一个 3600s 小时窗口内。
    for _ in range(100):
        assert limiter.check('ops_demo').allowed
        clock.advance(30)
    # 第 101 次由小时窗口拒绝：最早一次在 2000.0，3600s 窗口到 5600.0。
    denied = limiter.check('ops_demo')
    assert denied.allowed is False
    assert denied.limit == 100
    assert denied.window_seconds == 3600
    assert denied.used == 100
    assert denied.retry_after == 600
    # 满一小时后小时窗口同样滑出，恢复放行。
    clock.advance(600)
    assert limiter.check('ops_demo').allowed is True

def test_memory_store_capacity_is_bounded():
    store = MemoryRateLimitStore(max_keys=2)
    for operator_id in ('ops_a', 'ops_b', 'ops_c'):
        store.reserve(operator_id, 1000.0, 60, 20)
    assert store.size() == 2