"""Owner-only Open WebUI bridge. Never forward caller-supplied identity headers."""
import hmac
import os
import re
from urllib.parse import urlencode, urlsplit

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from open_webui.utils.auth import get_verified_user

router = APIRouter()
_ID = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
_ALLOWED = {
    'GET': (r'runs', rf'runs/{_ID}', rf'runs/{_ID}/events', rf'runs/{_ID}/progress', rf'runs/{_ID}/evidence', rf'runs/{_ID}/clarification', rf'runs/{_ID}/clarifications', rf'runs/{_ID}/artifacts', rf'artifacts/{_ID}', r'memories', r'memories/search', r'schedules', r'inbox', r'capabilities'),
    'POST': (r'runs', rf'runs/{_ID}/commands', rf'runs/{_ID}/clarification/{_ID}', rf'runs/{_ID}/title', r'memories', rf'memories/{_ID}/confirm', r'schedules', rf'schedules/{_ID}/(?:pause|resume|run)', rf'inbox/{_ID}/(?:read|dismiss)'),
    'DELETE': (rf'memories/{_ID}', rf'schedules/{_ID}'),
}


def owner(user, request):
    if os.getenv('AGENT_PLATFORM_PREVIEW_ENABLED', '').lower() != 'true':
        raise HTTPException(404, 'Not found')
    # Require an explicit bearer token: cookie-only cross-site requests are not accepted.
    if not request.headers.get('authorization', '').startswith('Bearer '):
        raise HTTPException(401, 'Bearer authentication required')
    provider = os.getenv('AGENT_PLATFORM_OIDC_PROVIDER', '')
    expected = os.getenv('AGENT_PLATFORM_OWNER_SUBJECT', '')
    record = (user.oauth or {}).get(provider) if provider else None
    subject = record.get('sub') if isinstance(record, dict) else None
    if not expected or not isinstance(subject, str) or not hmac.compare_digest(subject.encode('utf-8'), expected.encode('utf-8')):
        raise HTTPException(403, 'Access denied')
    return expected


@router.get('/access')
async def access(request: Request, user=Depends(get_verified_user)):
    owner(user, request)
    return {'allowed': True}


@router.api_route('/{path:path}', methods=['GET', 'POST', 'DELETE'])
async def bridge(path: str, request: Request, user=Depends(get_verified_user)):
    subject = owner(user, request)
    if not any(re.fullmatch(pattern, path) for pattern in _ALLOWED.get(request.method, ())):
        raise HTTPException(404, 'Not found')
    query = ''
    if path == 'memories/search':
        if set(request.query_params) != {'q'} or len(request.query_params.getlist('q')) != 1:
            raise HTTPException(400, 'Invalid search')
        query = '?' + urlencode({'q': request.query_params['q']})
    token = os.getenv('AGENT_PLATFORM_BRIDGE_TOKEN', '')
    base = os.getenv('AGENT_PLATFORM_API_URL', '')
    parsed = urlsplit(base)
    if len(token.encode()) < 32 or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        raise HTTPException(503, 'Agent platform bridge is not configured')
    headers = {'Authorization': f'Bearer {token}', 'X-Agent-Owner': subject}
    for name in ('content-type', 'idempotency-key', 'last-event-id'):
        if name in request.headers:
            headers[name] = request.headers[name]
    body = await request.body()
    if len(body) > 131072:
        raise HTTPException(413, 'Request too large')
    # SSE needs an open response; the generator owns and closes both objects on disconnect.
    timeout = aiohttp.ClientTimeout(total=None, connect=5, sock_connect=5, sock_read=None if path.endswith('/events') else 30)
    session = aiohttp.ClientSession(timeout=timeout, trust_env=False)
    try:
        upstream = await session.request(request.method, f'{base.rstrip("/")}/api/agent-platform/v1/{path}{query}', headers=headers, data=body, allow_redirects=False)
    except (aiohttp.ClientError, TimeoutError):
        await session.close()
        raise HTTPException(503, 'Agent platform unavailable')
    if path.endswith('/events') and upstream.status == 200:
        async def stream():
            try:
                async for chunk in upstream.content.iter_any():
                    yield chunk
            finally:
                upstream.close()
                await session.close()
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
    try:
        content = await upstream.read()
        return Response(content=content, status_code=upstream.status, media_type=upstream.headers.get('Content-Type', 'application/json'))
    finally:
        upstream.close()
        await session.close()
