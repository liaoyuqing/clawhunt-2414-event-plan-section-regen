# 并发上限：信号量 8，工作线程中的重活峰值不得超过 8。
from __future__ import annotations

import asyncio

import pytest

from app.api.ops import event_plans


@pytest.mark.asyncio
async def test_semaphore_limits_concurrency(monkeypatch):
    state = {'active': 0, 'peak': 0}

    async def fake_run(func, **kwargs):
        state['active'] += 1
        state['peak'] = max(state['peak'], state['active'])
        try:
            await asyncio.sleep(0.02)
            return None
        finally:
            state['active'] -= 1

    monkeypatch.setattr(event_plans, 'run_in_threadpool', fake_run)
    await asyncio.gather(*[event_plans._run_regeneration() for _ in range(20)])
    print('CONCURRENCY peak=' + str(state['peak']))
    assert state['peak'] <= 8, state
    assert state['active'] == 0, state
