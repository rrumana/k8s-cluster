"""Exercise the gateway HTTP handler with an isolated issuer and upstream."""
import json
import time
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

import codex_gateway as gateway


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_key = jwt.algorithms.RSAAlgorithm.to_jwk(self.signer.public_key(), as_dict=True)
        public_key.update(kid="test", alg="RS256", use="sig")
        self.forwarded = []

        async def jwks(request):
            return web.json_response({"keys": [public_key]})

        async def model(request):
            body = await request.json()
            self.forwarded.append((request.headers, body))
            if body.get("input") == "exercise namespace":
                call = {"type": "function_call", "name": body["tools"][0]["name"], "call_id": "example"}
                if not body.get("stream"):
                    return web.json_response({"output": [call]})
                events = [{"type": "response.output_item.added", "item": call},
                          {"type": "response.function_call_arguments.done", "name": call["name"]},
                          {"type": "response.completed", "response": {"output": [call]}}]
                payload = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
                return web.Response(text=payload + "data: [DONE]\n\n", content_type="text/event-stream")
            return web.Response(text="data: done\n\n", content_type="text/event-stream")

        backend = web.Application()
        backend.router.add_get("/jwks/", jwks)
        backend.router.add_post("/responses", model)
        fixture = TestServer(backend)
        await fixture.start_server()
        self.addAsyncCleanup(fixture.close)
        self.enterContext(patch.object(gateway, "ISSUER", str(fixture.make_url("/"))))
        self.enterContext(patch.object(gateway, "UPSTREAM", str(fixture.make_url("/responses"))))
        self.enterContext(patch.dict("os.environ", LITELLM_MASTER_KEY="test-upstream"))
        app = web.Application()
        app.cleanup_ctx.append(gateway.clients)
        app.router.add_post("/v1/responses", gateway.responses)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def claims(self):
        now = int(time.time())
        return {"iss": gateway.ISSUER, "aud": gateway.CLIENT, "azp": gateway.CLIENT,
                "sub": gateway.OWNER, "scope": "openid offline_access", "uid": "fixture",
                "exp": now + 60, "iat": now}

    async def send(self, claims, **fields):
        token = jwt.encode(claims, self.signer, algorithm="RS256", headers={"kid": "test"})
        return await self.client.post("/v1/responses", json={"model": gateway.MODEL, "input": "hello", **fields},
                                      headers={"Authorization": "Bearer " + token, "X-Forwarded-User": "fixture"})

    async def test_owner_stream_and_credential_boundary(self):
        result = await self.send(self.claims(), stream=True, store=True, metadata={"test": "private"},
                                 tools=[{"type": "function", "name": "local"}])
        self.assertEqual(result.status, 200)
        self.assertEqual(result.content_type, "text/event-stream")
        self.assertEqual(await result.text(), "data: done\n\n")
        headers, payload = self.forwarded[0]
        self.assertEqual(headers["Authorization"], "Bearer test-upstream")
        self.assertNotIn("X-Forwarded-User", headers)
        self.assertIs(payload["store"], False)
        self.assertNotIn("metadata", payload)

    async def test_only_owner_access_tokens(self):
        for overrides, status in [
            ({"iss": "other"}, 401), ({"aud": "other"}, 401), ({"azp": "other"}, 401),
            ({"exp": 1}, 401), ({"sub": "another-user"}, 403), ({"scope": "email"}, 403),
        ]:
            with self.subTest(overrides=overrides):
                self.assertEqual((await self.send(self.claims() | overrides)).status, status)
        id_claims = self.claims()
        for field in ("azp", "uid", "scope"):
            del id_claims[field]
        self.assertEqual((await self.send(id_claims)).status, 401)
        self.assertFalse(self.forwarded)

    async def test_codex_namespace_and_replayed_tool_result(self):
        ns = "mcp__fixture"
        tools = [{"type": "namespace", "name": ns, "tools": [{"type": "function", "name": "probe"}]},
                 {"type": "custom", "name": "apply_patch"}, {"type": "tool_search", "execution": "client"}]
        response = await self.send(self.claims(), input="exercise namespace", tools=tools, tool_choice="auto", stream=True)
        self.assertEqual(response.status, 200)
        events = [json.loads(line[6:]) for line in (await response.text()).splitlines() if line.startswith("data: {")]
        named = [events[0]["item"], events[1], events[2]["response"]["output"][0]]
        self.assertEqual([(item["namespace"], item["name"]) for item in named], [(ns, "probe")] * 3)
        flattened = self.forwarded[-1][1]["tools"]
        self.assertEqual(len(flattened), 1)
        response = await self.send(self.claims(), input="exercise namespace", tools=tools,
                                   tool_choice={"type": "function", "namespace": ns, "name": "probe"})
        calls = (await response.json())["output"]
        self.assertEqual(calls, [{"type": "function_call", "name": "probe", "namespace": ns, "call_id": "example"}])
        self.assertEqual(self.forwarded[-1][1]["tool_choice"]["name"], flattened[0]["name"])
        output = {"type": "function_call_output", "call_id": "example", "output": "local result"}
        response = await self.send(self.claims(), tools=tools, input=calls + [output])
        self.assertEqual(response.status, 200)
        replay = self.forwarded[-1][1]["input"]
        self.assertEqual(replay, [{"type": "function_call", "name": flattened[0]["name"], "call_id": "example"}, output])

    async def test_optional_unsupported_tools_allow_text_and_plain_functions(self):
        for extra in ([], [{"type": "function", "name": "exec_command"}]):
            result = await self.send(self.claims(), tools=[{"type": "web_search"}, *extra], tool_choice="auto")
            self.assertEqual(result.status, 200)
            self.assertEqual(self.forwarded[-1][1].get("tools", []), extra)

    async def test_only_local_model_and_client_tools(self):
        for fields in ({"model": "other"}, {"api_base": "elsewhere"}, {"tools": [None]},
                       {"tools": [{"type": "web_search"}], "tool_choice": "required"},
                       {"tools": [{"type": "web_search"}], "tool_choice": {"type": "web_search"}}):
            self.assertEqual((await self.send(self.claims(), **fields)).status, 400)
        self.assertFalse(self.forwarded)
