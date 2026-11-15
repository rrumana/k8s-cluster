"""Security and forwarding tests without importing the full Open WebUI app."""
import importlib.util
import os
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

root = Path(__file__).resolve().parents[4]
for name in ('open_webui', 'open_webui.utils', 'open_webui.utils.auth'):
    sys.modules.setdefault(name, types.ModuleType(name))
def verified_user():
    return SimpleNamespace(oauth={'oidc': {'sub': 'owner-subject'}})
sys.modules['open_webui.utils.auth'].get_verified_user = verified_user
spec = importlib.util.spec_from_file_location('agent_bridge', root / 'cluster/apps/ai/agent-platform/ui/bridge.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
app = FastAPI()
app.include_router(bridge.router, prefix='/bridge')
client = TestClient(app)


def configure(monkeypatch):
    monkeypatch.setenv('AGENT_PLATFORM_PREVIEW_ENABLED', 'true')
    monkeypatch.setenv('AGENT_PLATFORM_OIDC_PROVIDER', 'oidc')
    monkeypatch.setenv('AGENT_PLATFORM_OWNER_SUBJECT', 'owner-subject')
    monkeypatch.setenv('AGENT_PLATFORM_BRIDGE_TOKEN', 's' * 32)
    monkeypatch.setenv('AGENT_PLATFORM_API_URL', 'http://internal.example:8080')


def test_identity_and_bearer_required(monkeypatch):
    configure(monkeypatch)
    monkeypatch.delenv('AGENT_PLATFORM_PREVIEW_ENABLED')
    assert client.get('/bridge/access', headers={'authorization': 'Bearer session'}).status_code == 404
    monkeypatch.setenv('AGENT_PLATFORM_PREVIEW_ENABLED', 'true')
    assert client.get('/bridge/access').status_code == 401
    assert client.get('/bridge/access', headers={'authorization': 'Bearer session'}).status_code == 200
    app.dependency_overrides[verified_user] = lambda: SimpleNamespace(oauth={'oidc': {'sub': 'someone-else'}})
    try:
        assert client.get('/bridge/access', headers={'authorization': 'Bearer session', 'X-Agent-Owner': 'owner-subject'}).status_code == 403
    finally:
        app.dependency_overrides.clear()
    monkeypatch.setenv('AGENT_PLATFORM_OIDC_PROVIDER', 'wrong-provider')
    assert client.get('/bridge/access', headers={'authorization': 'Bearer session'}).status_code == 403


def test_forward_only_allowlisted_headers_and_routes(monkeypatch):
    configure(monkeypatch)
    calls = []
    class Upstream:
        status = 200
        headers = {'Content-Type': 'application/json'}
        async def read(self): return b'[]'
        def close(self): pass
    class Session:
        def __init__(self, **kwargs): pass
        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return Upstream()
        async def close(self): pass
    with patch.object(bridge.aiohttp, 'ClientSession', Session):
        res = client.get('/bridge/runs', headers={'authorization': 'Bearer session', 'X-Agent-Owner': 'attacker', 'X-Other': 'bad'})
        assert res.status_code == 200
        assert calls[0][2]['headers'] == {'Authorization': 'Bearer ' + 's' * 32, 'X-Agent-Owner': 'owner-subject'}
        assert calls[0][2]['allow_redirects'] is False
        assert client.get('/bridge/runs/not-a-uuid', headers={'authorization': 'Bearer session'}).status_code == 404
        assert client.get('/bridge/admin', headers={'authorization': 'Bearer session'}).status_code == 404
        assert len(calls) == 1
        resource = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        assert client.get('/bridge/artifacts/' + resource, headers={'authorization': 'Bearer session'}).status_code == 200
        assert client.get('/bridge/runs/' + resource + '/artifacts', headers={'authorization': 'Bearer session'}).status_code == 200
        assert client.get('/bridge/artifacts/not-a-uuid', headers={'authorization': 'Bearer session'}).status_code == 404
        assert len(calls) == 3
        for method, path in [('POST', '/bridge/memories'), ('POST', '/bridge/memories/' + resource + '/confirm'), ('DELETE', '/bridge/memories/' + resource)]:
            response = client.request(method, path, headers={'authorization': 'Bearer session', 'idempotency-key': 'stable-fixture-key'})
            assert response.status_code == 200
            assert calls[-1][2]['headers']['idempotency-key'] == 'stable-fixture-key'
        for method, path in [
            ('GET', '/bridge/schedules'), ('GET', '/bridge/inbox'), ('GET', '/bridge/capabilities'),
            ('GET', '/bridge/runs/' + resource + '/progress'), ('GET', '/bridge/runs/' + resource + '/evidence'), ('GET', '/bridge/runs/' + resource + '/clarification'), ('GET', '/bridge/runs/' + resource + '/clarifications'), ('POST', '/bridge/runs/' + resource + '/clarification/' + resource), ('POST', '/bridge/runs/' + resource + '/title'),
            ('POST', '/bridge/schedules'), ('POST', '/bridge/schedules/' + resource + '/pause'),
            ('POST', '/bridge/schedules/' + resource + '/resume'), ('POST', '/bridge/schedules/' + resource + '/run'),
            ('DELETE', '/bridge/schedules/' + resource), ('POST', '/bridge/inbox/' + resource + '/read'),
            ('POST', '/bridge/inbox/' + resource + '/dismiss'),
        ]:
            response = client.request(method, path, headers={'authorization': 'Bearer session', 'idempotency-key': 'stable-fixture-key'})
            assert response.status_code == 200
            assert calls[-1][2]['headers']['idempotency-key'] == 'stable-fixture-key'
        response = client.get('/bridge/memories/search?q=solar%20preferences', headers={'authorization': 'Bearer session'})
        assert response.status_code == 200
        assert calls[-1][1].endswith('/memories/search?q=solar+preferences')
        assert client.get('/bridge/memories/search?q=a&q=b', headers={'authorization': 'Bearer session'}).status_code == 400
        assert client.get('/bridge/memories/search?unexpected=a', headers={'authorization': 'Bearer session'}).status_code == 400
        assert client.get('/bridge/runs/not-a-uuid/progress', headers={'authorization': 'Bearer session'}).status_code == 404
        assert client.post('/bridge/runs/' + resource + '/progress', headers={'authorization': 'Bearer session'}).status_code == 404
        assert client.post('/bridge/schedules/' + resource + '/unexpected', headers={'authorization': 'Bearer session'}).status_code == 404
