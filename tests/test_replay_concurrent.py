# 先写后判：同一签名并发到达时，数据库唯一约束保证恰好一个请求占位成功。
from __future__ import annotations

import threading
import time

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import MAX_ENTRIES, ReplayGuard, _claim_signature
from app.models import Base, OpsSignatureNonce


def test_concurrent_same_signature_only_one_wins(tmp_path):
    url = 'sqlite:///' + str(tmp_path / 'race.db')
    engine = create_engine(url, future=True, connect_args={'check_same_thread': False, 'timeout': 30})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    signature = 'a' * 64
    barrier = threading.Barrier(2)
    results: list[bool] = []
    errors: list[str] = []

    def worker() -> None:
        session = factory()
        try:
            barrier.wait(timeout=10)
            results.append(_claim_signature(session, signature, 'ops_demo', time.time(), 120))
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert sorted(results) == [False, True]
    with factory() as check:
        assert check.execute(select(func.count()).select_from(OpsSignatureNonce)).scalar_one() == 1


def test_replay_guard_cache_is_bounded():
    guard = ReplayGuard(window_seconds=120)
    now = time.time()
    for index in range(MAX_ENTRIES + 500):
        assert guard.accept(format(index, '064x'), now + index * 0.001) is True
    assert len(guard._seen) == MAX_ENTRIES

def test_http_concurrent_same_signature_one_202_one_401(tmp_path):
    # 两个独立 app 实例（各自 LRU）+ 同一个文件库：并发提交同一签名，只能有一个 202。
    import json
    from dataclasses import replace

    from fastapi.testclient import TestClient

    from app.core import config as config_module
    from app.core.config import get_settings
    from app.core.db import get_engine, get_sessionmaker
    from app.main import create_app
    from app.models import Base
    from app.seed import seed_operators
    from tests.conftest import draft_path, seed_draft
    from tests.signing import signed_headers

    url = 'sqlite:///' + str(tmp_path / 'http-race.db')
    engine = get_engine(url)
    Base.metadata.create_all(engine)
    factory = get_sessionmaker(url)
    with factory() as session:
        seed_operators(session)
        draft = seed_draft(session)

    original_settings = get_settings()
    config_module._settings = replace(original_settings, database_url=url)
    try:
        path = draft_path(draft.id, 'agenda')
        body = json.dumps({'instruction': '并发重放'}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        headers = {'Content-Type': 'application/json', **signed_headers(method='POST', path=path, body=body)}
        barrier = threading.Barrier(2)
        codes: list[int] = []

        def call(client) -> None:
            barrier.wait(timeout=10)
            response = client.post(path, content=body, headers=headers)
            codes.append(response.status_code)

        with TestClient(create_app()) as first, TestClient(create_app()) as second:
            threads = [threading.Thread(target=call, args=(client,)) for client in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
    finally:
        config_module._settings = original_settings

    print('CONCURRENT_CODES=' + ','.join(str(code) for code in sorted(codes)))
    assert sorted(codes) == [202, 401]
