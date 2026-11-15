"""Bounded DeepSeek client boundary. Request bodies and credentials are never logged."""
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import select
import signal
import socket
import threading
import time
from collections import deque

MODEL = "DeepSeek-V4.1-Flash-1017"
UPSTREAM_HOST = "llm-gateway.ai.svc.cluster.local"
UPSTREAM_PORT = 4000
MAX_BODY = 8 * 1024 * 1024
CLIENT_KEY = os.environ["AGENT_API_KEY"]
MASTER_KEY = os.environ["GATEWAY_MASTER_KEY"]
MAX_INFLIGHT = 16
MODEL_SLOTS = threading.BoundedSemaphore(MAX_INFLIGHT)
MAX_RESEARCH = 14
RESEARCH_ACTIVE = 0
MAX_WAITERS = 14
MAX_QUEUE_WAIT_SECONDS = 300
MAX_UPSTREAM_SECONDS = 3600
DRAIN_TIMEOUT_SECONDS = 3600
QUEUE = deque()
QUEUE_LOCK = threading.Condition()
DEFAULT_OUTPUT = 65536
MAX_OUTPUT = 131072


def admit_model(connection, server, work_class='control'):
    """FIFO bounded admission; disconnected queued callers never dispatch."""
    global RESEARCH_ACTIVE
    poller = select.poll()
    poller.register(connection.fileno(), select.POLLHUP | select.POLLERR | getattr(select, 'POLLRDHUP', 0))
    with QUEUE_LOCK:
        if server.draining.is_set():
            return 'draining'
        eligible = lambda kind: kind != 'research' or RESEARCH_ACTIVE < MAX_RESEARCH
        if not QUEUE and eligible(work_class) and MODEL_SLOTS.acquire(blocking=False):
            if work_class == 'research': RESEARCH_ACTIVE += 1
            server.active[connection] = None
            return 'admitted'
        if len(QUEUE) >= MAX_WAITERS:
            # A full queue of ineligible research must not strand reserved control slots.
            if work_class == 'control' and not any(eligible(kind) for _, kind in QUEUE) and MODEL_SLOTS.acquire(blocking=False):
                server.active[connection] = None
                return 'admitted'
            return 'full'
        ticket = object()
        entry = (ticket, work_class)
        QUEUE.append(entry)
        deadline = time.monotonic() + MAX_QUEUE_WAIT_SECONDS
        try:
            while True:
                if server.draining.is_set():
                    return 'draining'
                if poller.poll(0):
                    return 'disconnected'
                first = next((item for item in QUEUE if eligible(item[1])), None)
                if first is entry and MODEL_SLOTS.acquire(blocking=False):
                    QUEUE.remove(entry)
                    if work_class == 'research': RESEARCH_ACTIVE += 1
                    server.active[connection] = None
                    QUEUE_LOCK.notify_all()
                    return 'admitted'
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return 'timeout'
                QUEUE_LOCK.wait(min(remaining, 0.25))
        finally:
            if entry in QUEUE:
                QUEUE.remove(entry)
                QUEUE_LOCK.notify_all()


def release_model(server=None, connection=None, work_class='control'):
    global RESEARCH_ACTIVE
    with QUEUE_LOCK:
        if work_class == 'research': RESEARCH_ACTIVE -= 1
        MODEL_SLOTS.release()
        if server is not None:
            server.active.pop(connection, None)
        QUEUE_LOCK.notify_all()


def unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate JSON field')
        obj[key] = value
    return obj


def apply_agent_budget(body):
    body = dict(body)
    fields = [f for f in ('max_tokens', 'max_completion_tokens') if body.get(f) is not None]
    if len(fields) > 1:
        raise ValueError('Specify only one output token limit')
    field = fields[0] if fields else 'max_tokens'
    total = body[field] if fields else DEFAULT_OUTPUT
    if type(total) is not int or not 1 <= total <= MAX_OUTPUT:
        raise ValueError('Output token limit must be 1 through 131072')
    body[field] = total
    if body.get('reasoning_effort') is None:
        body['reasoning_effort'] = 'high'
    requested = body.get('thinking_budget')
    if requested is not None:
        if type(requested) is not int or not 1 <= requested <= 65536 or requested > total-16:
            raise ValueError('thinking_budget must be positive, at most 65536, and leave answer room')
    elif total < 32:
        body['reasoning_effort'] = 'none'
    else:
        body['thinking_budget'] = min(16384 if total <= DEFAULT_OUTPUT else 32768, total//2)
    return body


class Server(ThreadingHTTPServer):
    # Keep admitted streams alive when serve_forever exits during shutdown.
    daemon_threads = False
    request_queue_size = 32
    # Leave room for health checks and bounded refusals when model slots are full.
    slots = threading.BoundedSemaphore(32)

    def __init__(self, *args, **kwargs):
        self.draining = threading.Event()
        self.active = {}
        self.drain_thread = None
        super().__init__(*args, **kwargs)

    def begin_drain(self):
        with QUEUE_LOCK:
            if self.draining.is_set():
                return
            self.draining.set()
            QUEUE_LOCK.notify_all()
        self.drain_thread = threading.Thread(target=self.finish_drain, name='model-proxy-drain')
        self.drain_thread.start()

    def finish_drain(self):
        deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
        with QUEUE_LOCK:
            while self.active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # Bound shutdown even for a stalled request-body reader.
                    for downstream, upstream in list(self.active.items()):
                        for connection in (downstream, upstream):
                            if connection is not None:
                                try: connection.shutdown(socket.SHUT_RDWR)
                                except OSError: pass
                    break
                QUEUE_LOCK.wait(remaining)
        # HTTPServer.shutdown must run outside the serving/signal thread.
        self.shutdown()

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # Default traceback can contain request context; emit no private data.
        print("model proxy connection ended", flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *args):
        pass

    def reply(self, code, value):
        # OpenAI clients decode error as an object. A string hides the useful
        # failure behind a JSON unmarshalling exception during recovery.
        if isinstance(value.get("error"), str):
            value = dict(value, error={
                "message": value["error"],
                "type": "server_error" if code >= 500 else "invalid_request_error",
                "param": None,
                "code": "upstream_unavailable" if code >= 500 else str(code),
            })
        data = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def authenticated(self):
        values = self.headers.get_all("Authorization", [])
        return len(values) == 1 and hmac.compare_digest(
            values[0].encode(), ("Bearer " + CLIENT_KEY).encode()
        )

    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, {"healthy": True})
        if self.path == "/readyz":
            ready = not self.server.draining.is_set()
            return self.reply(200 if ready else 503, {"ready": ready})
        if not self.authenticated():
            return self.reply(401, {"error": "unauthorized"})
        if self.path != "/v1/models":
            return self.reply(404, {"error": "unknown endpoint"})
        self.reply(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "local"}]})

    def do_POST(self):
        if not self.authenticated():
            return self.reply(401, {"error": "unauthorized"})
        if self.path != "/v1/chat/completions":
            return self.reply(404, {"error": "unknown endpoint"})
        values = self.headers.get_all("X-Kagent-Work-Class", [])
        if len(values) > 1 or (values and values[0] != 'research'):
            return self.reply(400, {"error": "invalid work class"})
        work_class = values[0] if values else 'control'
        admission = admit_model(self.connection, self.server, work_class)
        if admission == 'disconnected':
            return
        if admission != 'admitted':
            if admission == 'draining':
                return self.reply(503, {"error": "model proxy is draining"})
            return self.reply(429, {"error": "model admission queue unavailable"})
        try:
            self.forward()
        finally:
            release_model(self.server, self.connection, work_class)

    def forward(self):
        try:
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Encoding", "identity") != "identity":
                return self.reply(400, {"error": "unsupported body encoding"})
            lengths = self.headers.get_all("Content-Length", [])
            length = int(lengths[0]) if len(lengths) == 1 else -1
            if length <= 0 or length > MAX_BODY:
                return self.reply(413, {"error": "request body exceeds limit"})
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self.reply(400, {"error": "incomplete request body"})
            body = json.loads(raw, object_pairs_hook=unique_json_object)
            if not isinstance(body, dict) or body.get("model") != MODEL:
                return self.reply(403, {"error": "model is not allowed"})
            allowed = {"model", "messages", "tools", "tool_choice", "parallel_tool_calls",
                       "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop",
                       "stream", "stream_options", "presence_penalty", "frequency_penalty",
                       "seed", "response_format", "reasoning_effort", "thinking_budget", "verbosity", "n"}
            if set(body) - allowed or body.get("n", 1) != 1:
                return self.reply(400, {"error": "unsupported completion option"})
            if not isinstance(body.get("messages"), list):
                return self.reply(400, {"error": "invalid messages"})
            try:
                budget_headers = self.headers.get_all("X-Kagent-Thinking-Budget", [])
                if budget_headers:
                    if len(budget_headers) != 1 or 'thinking_budget' in body:
                        raise ValueError('Conflicting thinking budget')
                    budget = budget_headers[0]
                    if not budget.isascii() or not budget.isdecimal() or len(budget) > 5:
                        raise ValueError('Invalid thinking budget header')
                    body['thinking_budget'] = int(budget)
                body = apply_agent_budget(body)
            except ValueError as error:
                return self.reply(400, {'error': str(error)})
            data = json.dumps(body, separators=(",", ":")).encode()
        except (ValueError, TypeError, RecursionError, socket.timeout):
            return self.reply(400, {"error": "invalid JSON request"})

        # Admitted calls may dispatch at the signal boundary. This recheck
        # refuses body parsing that observes drain; dispatched streams continue.
        with QUEUE_LOCK:
            draining = self.server.draining.is_set()
        if draining:
            return self.reply(503, {"error": "model proxy is draining"})
        deadline = time.monotonic() + MAX_UPSTREAM_SECONDS
        upstream = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=MAX_UPSTREAM_SECONDS)
        stop = threading.Event()
        watcher = None
        started = False
        try:
            upstream.request("POST", "/v1/chat/completions", body=data, headers={
                "Authorization": "Bearer " + MASTER_KEY,
                "Content-Type": "application/json",
                "Accept": "text/event-stream" if body.get("stream") else "application/json",
            })
            upstream_socket = upstream.sock
            with QUEUE_LOCK:
                self.server.active[self.connection] = upstream_socket

            def cancel_on_disconnect():
                while not stop.wait(min(0.25, max(0, deadline - time.monotonic()))):
                    try:
                        if time.monotonic() >= deadline:
                            upstream_socket.shutdown(socket.SHUT_RDWR)
                            return
                        ready, _, _ = select.select([self.connection], [], [], 0)
                        if ready and not self.connection.recv(1, socket.MSG_PEEK):
                            upstream_socket.shutdown(socket.SHUT_RDWR)
                            return
                    except OSError:
                        return

            watcher = threading.Thread(target=cancel_on_disconnect, daemon=True)
            watcher.start()
            response = upstream.getresponse()
            if response.status != 200:
                return self.reply(502, {"error": "model upstream rejected request", "upstream_status": response.status})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if body.get("stream") else "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            started = True
            self.close_connection = True
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            if not started:
                try:
                    self.reply(502, {"error": "model upstream unavailable"})
                except OSError:
                    pass
        finally:
            stop.set()
            upstream.close()
            if watcher:
                watcher.join(timeout=1)


def run_server(host="0.0.0.0", port=8000):
    if not CLIENT_KEY or not MASTER_KEY:
        raise RuntimeError("model credentials are missing")
    server = Server((host, port), Handler)
    signal.signal(signal.SIGTERM, lambda *_: server.begin_drain())
    signal.signal(signal.SIGINT, lambda *_: server.begin_drain())
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
        if server.drain_thread:
            server.drain_thread.join()


if __name__ == "__main__":
    run_server()
