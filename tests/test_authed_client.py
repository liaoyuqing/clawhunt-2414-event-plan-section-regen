'''AuthedClient 必须把 httpx 的关键字参数透传给 TestClient.send。'''
from __future__ import annotations


def test_follow_redirects_kwarg_is_forwarded(client):
    resp = client.get('/healthz', follow_redirects=True)
    assert resp.status_code == 200
    assert resp.json() == {'status': 'ok'}
