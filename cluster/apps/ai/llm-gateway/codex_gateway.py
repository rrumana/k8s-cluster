"""Authenticate native Codex OAuth and stream Responses from the local model."""
import asyncio
import hashlib
import json
import os
from time import monotonic

import aiohttp
from aiohttp import web
import jwt

ISSUER = "https://auth.rcrumana.xyz/application/o/codex-homelab/"
CLIENT = "codex-homelab"
OWNER = "c582b58e-fc7d-446e-9a18-7c75d97c8801"
MODEL = "DeepSeek-V4.1-Flash-1214"
UPSTREAM = "http://llm-gateway.ai.svc.cluster.local:4000/v1/responses"
FIELDS = {
    "model", "stream", "input", "instructions", "tools", "tool_choice",
    "parallel_tool_calls", "reasoning", "store", "include", "prompt_cache_key",
    "client_metadata", "metadata", "max_output_tokens", "text", "temperature",
    "top_p", "truncation",
}


class SigningKeys:
    def __init__(self, session):
        self.session = session
        self.keys = {}
        self.expires = 0
        self.lock = asyncio.Lock()

    async def get(self, kid):
        async with self.lock:
            if monotonic() >= self.expires:
                # Refresh on a schedule. An unknown kid cannot force an HTTP call.
                self.keys = {}
                self.expires = monotonic() + 5
                try:
                    async with self.session.get(
                        ISSUER + "jwks/", timeout=aiohttp.ClientTimeout(total=5),
                        allow_redirects=False,
                    ) as response:
                        response.raise_for_status()
                        key_set = jwt.PyJWKSet.from_dict(await response.json())
                    self.keys = {key.key_id: key.key for key in key_set.keys
                                 if key.algorithm_name == "RS256" and key.public_key_use in (None, "sig")}
                    self.expires = monotonic() + 60
                except (aiohttp.ClientError, TimeoutError, ValueError, jwt.PyJWTError):
                    raise web.HTTPServiceUnavailable(text="Issuer keys unavailable") from None
        if not self.keys:
            raise web.HTTPServiceUnavailable(text="Issuer keys unavailable")
        if kid not in self.keys:
            raise jwt.InvalidTokenError("Unknown signing key")
        return self.keys[kid]


async def authorize(headers, keys):
    try:
        values = headers.getall("Authorization", [])
        if len(values) != 1:
            raise jwt.InvalidTokenError()
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 8192:
            raise jwt.InvalidTokenError()
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise jwt.InvalidTokenError()
        claims = jwt.decode(
            token, await keys.get(header["kid"]), algorithms=["RS256"],
            audience=CLIENT, issuer=ISSUER,
            options={"strict_aud": True, "require": ["aud", "iss", "iat", "exp", "sub", "azp", "uid", "scope"]},
        )
        if claims["azp"] != CLIENT or not isinstance(claims["scope"], str):
            raise jwt.InvalidTokenError()
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Bearer realm="codex-homelab"'}) from None
    if claims["sub"] != OWNER or "openid" not in claims["scope"].split():
        raise web.HTTPForbidden()


def qualified_name(namespace, name):
    if not isinstance(namespace, str) or not namespace or not isinstance(name, str) or not name:
        raise web.HTTPBadRequest(text="Expected a namespace and function name")
    # Hash the pair to distinguish separators within names and truncated long names.
    digest = hashlib.sha256(json.dumps([namespace, name]).encode()).hexdigest()[:12]
    return f"{namespace}__{name}"[:49] + "__" + digest


def prepare_tools(body):
    tools = body.get("tools", [])
    if not isinstance(tools, list):
        raise web.HTTPBadRequest(text="Expected a list of tools")
    functions = []
    aliases = {}
    names = set()

    def add(tool, namespace=None):
        if not isinstance(tool, dict) or not isinstance(tool.get("type"), str):
            raise web.HTTPBadRequest(text="Expected a tool definition")
        if tool["type"] != "function":
            return
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            raise web.HTTPBadRequest(text="Expected a function name")
        if namespace is not None:
            alias = qualified_name(namespace, name)
            aliases[alias] = (namespace, name)
            tool = {**tool, "name": alias}
        if tool["name"] in names:
            raise web.HTTPBadRequest(text="Duplicate function name")
        names.add(tool["name"])
        functions.append(tool)

    for tool in tools:
        if isinstance(tool, dict) and tool.get("type") == "namespace":
            if not isinstance(tool.get("name"), str) or not tool["name"] or not isinstance(tool.get("tools"), list):
                raise web.HTTPBadRequest(text="Invalid tool namespace")
            for child in tool["tools"]:
                add(child, tool["name"])
        else:
            add(tool)

    choice = body.get("tool_choice", "auto")
    if isinstance(choice, dict) and choice.get("type") == "function":
        selected = choice.get("name")
        if choice.get("namespace") is not None:
            selected = qualified_name(choice["namespace"], selected)
        if not isinstance(selected, str) or selected not in names:
            raise web.HTTPBadRequest(text="Requested function is unavailable")
        body["tool_choice"] = {"type": "function", "name": selected}
    elif choice not in ("auto", "none", "required") or (choice == "required" and not functions):
        raise web.HTTPBadRequest(text="The selected tool is unavailable on the local model")
    if functions:
        body["tools"] = functions
    else:
        body.pop("tools", None)
        body.pop("tool_choice", None)

    # Codex replays prior calls using their original namespace and call_id.
    if isinstance(body.get("input"), list):
        for item in body["input"]:
            if isinstance(item, dict) and item.get("type") == "function_call" and item.get("namespace") is not None:
                item["name"] = qualified_name(item.pop("namespace"), item.get("name"))
    return aliases


def restore_names(event, aliases):
    def restore(item):
        if item.get("type") in ("function_call", "response.function_call_arguments.done") and item.get("name") in aliases:
            item["namespace"], item["name"] = aliases[item["name"]]

    restore(event)
    if "item" in event:
        restore(event["item"])
    for item in event.get("response", event).get("output", []):
        restore(item)


async def namespaced_stream(content, aliases):
    # LiteLLM emits one JSON data line per SSE event. HTTP chunks can split a
    # line anywhere, and the final response can exceed aiohttp's readline limit.
    pending = bytearray()
    async for chunk in content.iter_any():
        parts = chunk.split(b"\n")
        for part in parts[:-1]:
            pending.extend(part)
            if pending.startswith(b"data:") and b'"name"' in pending:
                event = json.loads(pending[5:])
                restore_names(event, aliases)
                yield b"data: " + json.dumps(event, separators=(",", ":")).encode() + b"\n"
            else:
                yield bytes(pending) + b"\n"
            pending.clear()
        pending.extend(parts[-1])
    if pending:
        yield bytes(pending)


def model_request(body):
    if not isinstance(body, dict) or body.get("model") != MODEL:
        raise web.HTTPBadRequest(text="Select the configured DeepSeek model")
    if body.keys() - FIELDS:
        raise web.HTTPBadRequest(text="Unsupported Responses field")
    aliases = prepare_tools(body)
    # These fields are client annotations. LiteLLM reserves metadata for proxy controls.
    body.pop("metadata", None)
    body.pop("client_metadata", None)
    body["store"] = False
    return body, aliases


SESSION = web.AppKey("session", aiohttp.ClientSession)
KEYS = web.AppKey("keys", SigningKeys)


async def responses(request):
    await authorize(request.headers, request.app[KEYS])
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    try:
        body, aliases = model_request(await request.json())
    except (ValueError, UnicodeError, RecursionError):
        raise web.HTTPBadRequest(text="Invalid JSON") from None

    headers = {"Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"]}
    try:
        upstream = await request.app[SESSION].post(UPSTREAM, json=body, headers=headers, allow_redirects=False)
    except (aiohttp.ClientError, TimeoutError):
        raise web.HTTPBadGateway(text="Model gateway unavailable") from None
    async with upstream:
        if upstream.status != 200:
            status = upstream.status if upstream.status in (400, 413, 422, 429, 503, 504) else 502
            return web.json_response({"error": {"message": "Local model gateway rejected the request",
                                                "type": "upstream_error"}}, status=status)
        if upstream.content_type not in ("application/json", "text/event-stream"):
            raise web.HTTPBadGateway(text="Unexpected model gateway response")
        if aliases and upstream.content_type == "application/json":
            result = await upstream.json()
            restore_names(result, aliases)
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        response = web.StreamResponse(headers={"Content-Type": upstream.content_type, "Cache-Control": "no-store"})
        await response.prepare(request)
        chunks = namespaced_stream(upstream.content, aliases) if aliases else upstream.content.iter_any()
        async for chunk in chunks:
            await response.write(chunk)
        return response


async def clients(app):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=3600),
                                     cookie_jar=aiohttp.DummyCookieJar()) as session:
        app[SESSION] = session
        app[KEYS] = SigningKeys(session)
        yield


async def health(request):
    return web.Response(text="ok")


if __name__ == "__main__":
    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.cleanup_ctx.append(clients)
    app.router.add_get("/health", health)
    app.router.add_post("/v1/responses", responses)
    web.run_app(app, port=8080, access_log=None, handler_cancellation=True)
