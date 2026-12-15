"""Exercise the gateway HTTP handler with an isolated issuer and upstream."""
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
            self.forwarded.append((request.headers, await request.json()))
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

    async def test_only_local_model_and_client_tools(self):
        for fields in ({"model": "other"}, {"tools": [{"type": "web_search"}]}, {"api_base": "elsewhere"}):
            self.assertEqual((await self.send(self.claims(), **fields)).status, 400)
        self.assertFalse(self.forwarded)
