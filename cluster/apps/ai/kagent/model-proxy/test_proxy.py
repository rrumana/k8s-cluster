"""Local synthetic tests: authentication, model/routing boundaries, streaming/cancel."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import threading
import unittest

os.environ["AGENT_API_KEY"] = "synthetic-agent-key"
os.environ["GATEWAY_MASTER_KEY"] = "synthetic-master-key"
spec = importlib.util.spec_from_file_location("proxy", Path(__file__).with_name("proxy.py"))
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
received = []
cancelled = threading.Event()


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        received.append((self.path, self.headers["Authorization"], body))
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"fixture":true}\n\n')
            self.wfile.flush()
            self.connection.settimeout(3)
            if self.connection.recv(1) == b"":
                cancelled.set()
            self.close_connection = True
        else:
            data = b'{"choices":[]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        proxy.UPSTREAM_HOST = "127.0.0.1"
        proxy.UPSTREAM_PORT = cls.upstream.server_port
        cls.server = proxy.Server(("127.0.0.1", 0), proxy.Handler)
        for s in (cls.server, cls.upstream):
            threading.Thread(target=s.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.upstream.shutdown()
        cls.server.server_close()
        cls.upstream.server_close()

    def request(self, body=None, key="synthetic-agent-key", path="/v1/chat/completions", method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=json.dumps(body or {"model": proxy.MODEL, "messages": []}),
                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        res = conn.getresponse()
        status, data = res.status, res.read()
        conn.close()
        return status, data

    def test_auth_model_and_routing_boundary(self):
        count = len(received)
        self.assertEqual(self.request(key="invalid")[0], 401)
        self.assertEqual(self.request({"model": "unapproved", "messages": []})[0], 403)
        self.assertEqual(self.request({"model": proxy.MODEL, "messages": [], "api_base": "http://unapproved"})[0], 400)
        self.assertEqual(self.request(path="/v1/embeddings")[0], 404)
        self.assertEqual(len(received), count)

    def test_master_key_is_replaced_and_not_returned(self):
        status, data = self.request()
        self.assertEqual(status, 200)
        self.assertNotIn(b"synthetic-master-key", data)
        self.assertEqual(received[-1][0:2], ("/v1/chat/completions", "Bearer synthetic-master-key"))

    def test_client_can_decode_failure_and_send_a_new_request(self):
        status, data = self.request({"model": proxy.MODEL, "messages": "invalid"})
        self.assertEqual(status, 400)
        error = json.loads(data)["error"]
        self.assertEqual(error["message"], "invalid messages")
        self.assertEqual(error["type"], "invalid_request_error")
        self.assertEqual(self.request()[0], 200)

    def test_upstream_outage_is_a_structured_retryable_failure(self):
        port = proxy.UPSTREAM_PORT
        proxy.UPSTREAM_PORT = 1
        try:
            status, data = self.request()
            self.assertEqual(status, 502)
            self.assertEqual(json.loads(data)["error"]["code"], "upstream_unavailable")
        finally:
            proxy.UPSTREAM_PORT = port
        self.assertEqual(self.request()[0], 200)

    def test_long_history_within_body_budget_can_continue(self):
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": "A brief exchange."} for i in range(300)]
        self.assertEqual(self.request({"model": proxy.MODEL, "messages": messages})[0], 200)
        self.assertEqual(received[-1][2]["messages"], messages)

    def test_agent_budgets_and_extended_override(self):
        self.assertEqual(self.request()[0], 200)
        self.assertEqual((received[-1][2]['max_tokens'], received[-1][2]['thinking_budget'],
                          received[-1][2]['reasoning_effort']), (65536, 16384, 'high'))
        self.assertEqual(self.request({'model': proxy.MODEL, 'messages': [], 'max_tokens': 131072})[0], 200)
        self.assertEqual(received[-1][2]['thinking_budget'], 32768)
        self.assertEqual(self.request({'model': proxy.MODEL, 'messages': [], 'max_completion_tokens': 32768})[0], 200)
        self.assertNotIn('max_tokens', received[-1][2])

    def test_budget_boundaries_reject_unsafe_values(self):
        for update in [{'max_tokens': 131073}, {'max_tokens': True}, {'max_tokens': False},
                       {'max_tokens': 0}, {'max_tokens': -1},
                       {'thinking_budget': 0}, {'thinking_budget': True},
                       {'max_tokens': 1024, 'thinking_budget': 1024},
                       {'max_tokens': 1024, 'max_completion_tokens': 1024}]:
            self.assertEqual(self.request(dict(model=proxy.MODEL, messages=[], **update))[0], 400)

    def test_oversized_body_is_refused_before_reading(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('POST', '/v1/chat/completions', headers={
            'Authorization': 'Bearer synthetic-agent-key',
            'Content-Length': str(proxy.MAX_BODY+1),
        })
        response = conn.getresponse()
        self.assertEqual(response.status, 413)
        response.read()
        conn.close()

    def test_concurrency_limit(self):
        for _ in range(proxy.MAX_INFLIGHT):
            self.assertTrue(proxy.MODEL_SLOTS.acquire(False))
        try:
            self.assertEqual(self.request()[0], 429)
            self.assertEqual(self.request(path='/healthz', method='GET')[0], 200)
        finally:
            for _ in range(proxy.MAX_INFLIGHT):
                proxy.MODEL_SLOTS.release()

    def test_stream_and_cancellation(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("POST", "/v1/chat/completions", json.dumps({"model": proxy.MODEL, "messages": [], "stream": True}),
                     {"Authorization": "Bearer synthetic-agent-key", "Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        self.assertEqual(res.read1(100), b'data: {"fixture":true}\n\n')
        res.close()
        conn.close()
        self.assertTrue(cancelled.wait(3), "downstream cancellation did not close upstream")


if __name__ == "__main__":
    unittest.main()
