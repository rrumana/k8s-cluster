"""Local HTTP/SIGTERM checks; only synthetic credentials and loopback traffic."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest

os.environ['AGENT_API_KEY'] = 'synthetic-agent-key'
os.environ['GATEWAY_MASTER_KEY'] = 'synthetic-master-key'
SOURCE = Path(__file__).with_name('proxy.py').resolve()
spec = importlib.util.spec_from_file_location('draining_proxy', SOURCE)
proxy = importlib.util.module_from_spec(spec); spec.loader.exec_module(proxy)
FIRST = b'data: {"fixture":true}\n\n'
DONE = b'data: [DONE]\n\n'


class Upstream(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *_): pass
    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.server.calls += 1
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Connection', 'close'); self.end_headers()
        self.wfile.write(FIRST); self.wfile.flush()
        self.close_connection = True
        while not self.server.release.wait(.02):
            readable, _, _ = select.select([self.connection], [], [], 0)
            if readable and not self.connection.recv(1, socket.MSG_PEEK):
                self.server.disconnected.set(); return
        try: self.wfile.write(DONE); self.wfile.flush()
        except OSError: self.server.disconnected.set()


class DrainTests(unittest.TestCase):
    def setUp(self):
        self.original = proxy.MODEL_SLOTS
        proxy.MODEL_SLOTS = threading.BoundedSemaphore(1)
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        self.upstream.release = threading.Event(); self.upstream.disconnected = threading.Event(); self.upstream.calls = 0
        proxy.UPSTREAM_HOST = '127.0.0.1'; proxy.UPSTREAM_PORT = self.upstream.server_port
        self.server = proxy.Server(('127.0.0.1', 0), proxy.Handler)
        self.threads = []
        for server in (self.server, self.upstream):
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start(); self.threads.append(thread)
        self.child = None

    def tearDown(self):
        self.upstream.release.set()
        if self.child is not None and self.child.poll() is None:
            self.child.kill(); self.child.wait(timeout=3)
        for server in (self.server, self.upstream): server.shutdown(); server.server_close()
        for thread in self.threads: thread.join(timeout=2)
        if self.server.drain_thread: self.server.drain_thread.join(timeout=2)
        proxy.MODEL_SLOTS = self.original

    def stream(self, port):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        connection.request('POST', '/v1/chat/completions', json.dumps({'model':proxy.MODEL,'messages':[{'role':'user','content':'synthetic-private-body-marker'}],'stream':True}), {'Authorization':'Bearer synthetic-agent-key','Content-Type':'application/json'})
        response = connection.getresponse(); self.assertEqual(response.status, 200)
        self.assertEqual(response.read1(len(FIRST)), FIRST)
        return connection, response

    def request(self, port, method='GET', path='/readyz'):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        data = json.dumps({'model':proxy.MODEL,'messages':[],'stream':True}) if method == 'POST' else None
        connection.request(method, path, data, {'Authorization':'Bearer synthetic-agent-key','Content-Type':'application/json'})
        response = connection.getresponse(); result = response.status, response.read(); connection.close(); return result

    def child_proxy(self, stream_limit=3, drain_limit=3):
        with socket.socket() as sock: sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
        code = f"import importlib.util,threading; s=importlib.util.spec_from_file_location('p',{str(SOURCE)!r}); p=importlib.util.module_from_spec(s); s.loader.exec_module(p); p.UPSTREAM_HOST='127.0.0.1'; p.UPSTREAM_PORT={self.upstream.server_port}; p.MODEL_SLOTS=threading.BoundedSemaphore(1); p.MAX_UPSTREAM_SECONDS={stream_limit}; p.DRAIN_TIMEOUT_SECONDS={drain_limit}; p.run_server('127.0.0.1',{port})"
        self.child = subprocess.Popen([sys.executable,'-c',code],env=dict(os.environ,AGENT_API_KEY='synthetic-agent-key',GATEWAY_MASTER_KEY='synthetic-master-key'),stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            self.assertIsNone(self.child.poll(), 'child proxy exited before readiness')
            try:
                if self.request(port)[0] == 200: return port
            except OSError: pass
            time.sleep(.02)
        self.fail('child proxy did not become ready')

    def assert_private_logs(self):
        output=self.child.communicate(timeout=1)[0]
        for value in (b'synthetic-private-body-marker',b'synthetic-agent-key',b'synthetic-master-key'):
            self.assertNotIn(value,output)

    def test_queued_and_new_requests_refused_while_active_stream_finishes(self):
        connection,response=self.stream(self.server.server_port)
        replies=[]
        waiter=threading.Thread(target=lambda:replies.append(self.request(self.server.server_port,'POST','/v1/chat/completions'))); waiter.start()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            with proxy.QUEUE_LOCK:
                if len(proxy.QUEUE)==1: break
            time.sleep(.01)
        with proxy.QUEUE_LOCK: self.assertEqual(len(proxy.QUEUE),1)
        self.server.begin_drain(); self.server.begin_drain()  # repeated TERM is harmless
        waiter.join(timeout=2); self.assertFalse(waiter.is_alive()); self.assertEqual(replies[0][0],503)
        self.assertEqual(self.request(self.server.server_port)[0],503)
        self.assertEqual(self.request(self.server.server_port,path='/healthz')[0],200)
        self.assertEqual(self.request(self.server.server_port,'POST','/v1/chat/completions')[0],503)
        self.assertEqual(self.upstream.calls,1)
        self.upstream.release.set(); self.assertIn(DONE,response.read()); response.close(); connection.close()
        self.server.drain_thread.join(timeout=2); self.assertFalse(self.server.drain_thread.is_alive())
        self.server.server_close()  # non-daemon handler threads have all completed
        with proxy.QUEUE_LOCK: self.assertFalse(self.server.active); self.assertFalse(proxy.QUEUE)

    def test_actual_sigterm_preserves_stream_until_normal_completion(self):
        port=self.child_proxy(); connection,response=self.stream(port)
        self.child.send_signal(signal.SIGTERM)
        deadline=time.monotonic()+1
        while time.monotonic()<deadline:
            if self.request(port)[0]==503: break
            time.sleep(.01)
        self.assertEqual(self.request(port)[0],503)
        self.assertEqual(self.request(port,path='/healthz')[0],200)
        self.assertEqual(self.request(port,'POST','/v1/chat/completions')[0],503)
        self.assertIsNone(self.child.poll(),'SIGTERM aborted an admitted stream')
        self.upstream.release.set(); self.assertIn(DONE,response.read()); response.close(); connection.close()
        self.assertEqual(self.child.wait(timeout=3),0)
        self.assert_private_logs()

    def test_sigterm_forced_deadline_bounds_stalled_upstream_and_idle_client(self):
        port=self.child_proxy(stream_limit=10,drain_limit=.3)
        connection,response=self.stream(port)
        started=time.monotonic(); self.child.send_signal(signal.SIGTERM)
        # Do not read/release the stream: shutdown must terminate blocked read1.
        self.assertEqual(self.child.wait(timeout=2),0)
        self.assertLess(time.monotonic()-started,1.5)
        self.assertTrue(self.upstream.disconnected.wait(1))
        self.assertNotIn(DONE,response.read()); response.close(); connection.close()
        self.assert_private_logs()

    def test_upstream_absolute_timeout_is_not_reset_by_an_open_stream(self):
        port=self.child_proxy(stream_limit=.3,drain_limit=3)
        connection,response=self.stream(port); started=time.monotonic()
        self.assertNotIn(DONE,response.read())
        self.assertLess(time.monotonic()-started,1.5)
        self.assertTrue(self.upstream.disconnected.wait(1))
        response.close(); connection.close()
        self.child.send_signal(signal.SIGTERM); self.assertEqual(self.child.wait(timeout=2),0)
        self.assert_private_logs()


if __name__ == '__main__': unittest.main()
