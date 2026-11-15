"""Local synthetic tests: authentication, model/routing boundaries, streaming/cancel."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import threading
import time
import concurrent.futures
import unittest

os.environ["AGENT_API_KEY"] = "synthetic-agent-key"
os.environ["GATEWAY_MASTER_KEY"] = "synthetic-master-key"
spec = importlib.util.spec_from_file_location("proxy", Path(__file__).with_name("proxy.py"))
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
received = []
cancelled = threading.Event()
upstream_gate = None
active = 0
max_active = 0
active_lock = threading.Lock()


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        global active, max_active
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        received.append((self.path, self.headers["Authorization"], body, self.headers.get("X-Kagent-Thinking-Budget"), self.headers.get("X-Kagent-Work-Class")))
        with active_lock:
            active += 1
            max_active = max(max_active, active)
        if upstream_gate is not None:
            upstream_gate.wait(4)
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
        with active_lock:
            active -= 1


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

    def request(self, body=None, key="synthetic-agent-key", path="/v1/chat/completions", method="POST", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request(method, path, body=json.dumps(body or {"model": proxy.MODEL, "messages": []}),
                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", **(headers or {})})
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

    def test_private_role_budget_is_validated_and_never_forwarded(self):
        for total, budget in ((16384, 2048), (8192, 1024)):
            body = {'model': proxy.MODEL, 'messages': [], 'max_tokens': total}
            self.assertEqual(self.request(body, headers={'X-Kagent-Thinking-Budget': str(budget)})[0], 200)
            self.assertEqual(received[-1][2]['thinking_budget'], budget)
            self.assertEqual(received[-1][2]['reasoning_effort'], 'high')
            self.assertIsNone(received[-1][3])
        count = len(received)
        for budget in ('', '-1', '+1', '1.0', '²', '0', '65536', '99999999999999999999', '1, 2'):
            self.assertEqual(self.request({'model': proxy.MODEL, 'messages': [], 'max_tokens': 8192},
                                          headers={'X-Kagent-Thinking-Budget': budget})[0], 400)
        for value in (1024, None):
            self.assertEqual(self.request({'model': proxy.MODEL, 'messages': [], 'thinking_budget': value},
                                          headers={'X-Kagent-Thinking-Budget': '1024'})[0], 400)
        self.assertEqual(self.request(key='invalid', headers={'X-Kagent-Thinking-Budget': 'broken'})[0], 401)
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        body = json.dumps({'model': proxy.MODEL, 'messages': []})
        conn.putrequest('POST', '/v1/chat/completions')
        conn.putheader('Authorization', 'Bearer synthetic-agent-key')
        conn.putheader('Content-Length', str(len(body)))
        conn.putheader('X-Kagent-Thinking-Budget', '1024')
        conn.putheader('X-Kagent-Thinking-Budget', '2048')
        conn.endheaders(body.encode())
        response = conn.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        conn.close()
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        duplicate = '{"model":"' + proxy.MODEL + '","messages":[],"thinking_budget":1024,"thinking_budget":2048}'
        conn.request('POST', '/v1/chat/completions', duplicate, {'Authorization': 'Bearer synthetic-agent-key'})
        response = conn.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        conn.close()
        self.assertEqual(len(received), count)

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
        original_wait = proxy.MAX_QUEUE_WAIT_SECONDS
        proxy.MAX_QUEUE_WAIT_SECONDS = 0.05
        for _ in range(proxy.MAX_INFLIGHT):
            self.assertTrue(proxy.MODEL_SLOTS.acquire(False))
        try:
            self.assertEqual(self.request()[0], 429)
            self.assertEqual(self.request(path='/healthz', method='GET')[0], 200)
        finally:
            proxy.MAX_QUEUE_WAIT_SECONDS = original_wait
            for _ in range(proxy.MAX_INFLIGHT):
                proxy.release_model()

    def test_research_cap_does_not_block_control_behind_waiting_research(self):
        global upstream_gate
        previous = proxy.MAX_RESEARCH
        proxy.MAX_RESEARCH = 1
        upstream_gate = threading.Event()
        count = len(received)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                first = pool.submit(self.request, headers={'X-Kagent-Work-Class': 'research'})
                deadline = time.monotonic() + 3
                while len(received) < count + 1 and time.monotonic() < deadline: time.sleep(.01)
                self.assertEqual(len(received), count + 1)
                second = pool.submit(self.request, headers={'X-Kagent-Work-Class': 'research'})
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    with proxy.QUEUE_LOCK:
                        if proxy.QUEUE: break
                    time.sleep(.01)
                control = pool.submit(self.request)
                deadline = time.monotonic() + 3
                while len(received) < count + 2 and time.monotonic() < deadline: time.sleep(.01)
                self.assertEqual(len(received), count + 2)
                self.assertIsNone(received[-1][4])
                self.assertIsNone(received[-2][4])
                self.assertFalse(second.done())
                upstream_gate.set()
                self.assertEqual([first.result()[0], second.result()[0], control.result()[0]], [200, 200, 200])
            self.assertEqual(proxy.RESEARCH_ACTIVE, 0)
        finally:
            upstream_gate.set()
            upstream_gate = None
            proxy.MAX_RESEARCH = previous

    def test_work_class_is_authenticated_strict_and_not_duplicated(self):
        count = len(received)
        self.assertEqual(self.request(key='invalid', headers={'X-Kagent-Work-Class': 'bad'})[0], 401)
        for value in ('control', '', 'Research', 'research, research'):
            self.assertEqual(self.request(headers={'X-Kagent-Work-Class': value})[0], 400)
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        body = json.dumps({'model': proxy.MODEL, 'messages': []})
        conn.putrequest('POST', '/v1/chat/completions')
        conn.putheader('Authorization', 'Bearer synthetic-agent-key')
        conn.putheader('Content-Length', str(len(body)))
        conn.putheader('X-Kagent-Work-Class', 'research')
        conn.putheader('X-Kagent-Work-Class', 'research')
        conn.endheaders(body.encode())
        response = conn.getresponse()
        self.assertEqual(response.status, 400)
        response.read(); conn.close()
        self.assertEqual(len(received), count)

    def test_full_research_queue_still_admits_two_control_requests(self):
        global upstream_gate
        upstream_gate = threading.Event()
        count = len(received)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=30) as pool:
                active_research = [pool.submit(self.request, headers={'X-Kagent-Work-Class': 'research'}) for _ in range(14)]
                deadline = time.monotonic() + 3
                while len(received) < count + 14 and time.monotonic() < deadline: time.sleep(.01)
                self.assertEqual(len(received), count + 14)
                queued_research = [pool.submit(self.request, headers={'X-Kagent-Work-Class': 'research'}) for _ in range(14)]
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    with proxy.QUEUE_LOCK:
                        if len(proxy.QUEUE) == 14: break
                    time.sleep(.01)
                with proxy.QUEUE_LOCK: self.assertEqual(len(proxy.QUEUE), 14)
                control = [pool.submit(self.request) for _ in range(2)]
                deadline = time.monotonic() + 3
                while len(received) < count + 16 and time.monotonic() < deadline: time.sleep(.01)
                self.assertEqual(len(received), count + 16)
                self.assertTrue(all(not f.done() for f in queued_research))
                upstream_gate.set()
                self.assertTrue(all(f.result()[0] == 200 for f in active_research + queued_research + control))
            self.assertEqual(proxy.RESEARCH_ACTIVE, 0)
        finally:
            upstream_gate.set()
            upstream_gate = None

    def test_nineteen_requests_queue_without_exceeding_sixteen_upstream(self):
        global upstream_gate, max_active
        upstream_gate = threading.Event()
        with active_lock:
            max_active = 0
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=19) as pool:
                futures = [pool.submit(self.request) for _ in range(19)]
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    with active_lock:
                        if active == 16:
                            break
                    time.sleep(0.01)
                with active_lock:
                    self.assertEqual(active, 16)
                upstream_gate.set()
                self.assertEqual([future.result()[0] for future in futures], [200] * 19)
            self.assertLessEqual(max_active, 16)
        finally:
            upstream_gate.set()
            upstream_gate = None

    def test_disconnected_waiter_is_not_dispatched(self):
        for _ in range(proxy.MAX_INFLIGHT):
            self.assertTrue(proxy.MODEL_SLOTS.acquire(False))
        count = len(received)
        try:
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
            conn.request('POST', '/v1/chat/completions', json.dumps({'model':proxy.MODEL,'messages':[]}),
                         {'Authorization':'Bearer synthetic-agent-key','Content-Type':'application/json'})
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                with proxy.QUEUE_LOCK:
                    if proxy.QUEUE: break
                time.sleep(0.01)
            conn.close()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                with proxy.QUEUE_LOCK:
                    if not proxy.QUEUE: break
                time.sleep(0.02)
            with proxy.QUEUE_LOCK:
                self.assertFalse(proxy.QUEUE)
        finally:
            for _ in range(proxy.MAX_INFLIGHT): proxy.release_model()
        self.assertEqual(len(received), count)

    def test_stream_and_cancellation(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        conn.request("POST", "/v1/chat/completions", json.dumps({"model": proxy.MODEL, "messages": [], "stream": True}),
                     {"Authorization": "Bearer synthetic-agent-key", "Content-Type": "application/json", "X-Kagent-Work-Class": "research"})
        res = conn.getresponse()
        self.assertEqual(res.status, 200)
        self.assertEqual(res.read1(100), b'data: {"fixture":true}\n\n')
        res.close()
        conn.close()
        self.assertTrue(cancelled.wait(3), "downstream cancellation did not close upstream")
        deadline = time.monotonic() + 3
        while proxy.RESEARCH_ACTIVE and time.monotonic() < deadline: time.sleep(.01)
        self.assertEqual(proxy.RESEARCH_ACTIVE, 0)


if __name__ == "__main__":
    unittest.main()
