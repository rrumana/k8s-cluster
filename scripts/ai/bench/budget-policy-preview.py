"""Disposable LiteLLM integration test using a loopback synthetic backend only."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import threading
import time

received = []


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        received.append(body)
        data = json.dumps({'id': 'synthetic-budget-probe', 'object': 'chat.completion',
            'created': 0, 'model': 'DeepSeek-V4.1-Flash-1017',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'fixture'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(('127.0.0.1', 18081), Backend)
threading.Thread(target=server.serve_forever, daemon=True).start()
env = dict(os.environ, PYTHONPATH='/policy', LITELLM_LOCAL_MODEL_COST_MAP='True')
log = open('/tmp/preview.log', 'w+')
child = subprocess.Popen(['litellm', '--config', '/policy/config.yaml', '--host', '127.0.0.1',
                          '--port', '4000', '--num_workers', '1'], env=env, stdout=log, stderr=log)
checks = []
try:
    deadline = time.monotonic()+150
    while time.monotonic() < deadline:
        try:
            c = http.client.HTTPConnection('127.0.0.1', 4000, timeout=2)
            c.request('GET', '/health/readiness')
            r = c.getresponse(); r.read(); c.close()
            if r.status == 200:
                break
        except OSError:
            pass
        if child.poll() is not None:
            raise RuntimeError('preview exited during startup')
        time.sleep(1)
    else:
        raise RuntimeError('preview startup deadline')
    cases = [({}, 200, 131072, 32768),
             ({'max_tokens': 65536, 'thinking_budget': 16384}, 200, 65536, 16384),
             ({'max_tokens': 131072, 'thinking_budget': 32768}, 200, 131072, 32768),
             ({'max_tokens': 1024}, 200, 1024, 512),
             ({'max_tokens': 8}, 200, 8, 4),
             ({'max_tokens': 131073}, 400, None, None),
             ({'max_tokens': 1024, 'thinking_budget': 1024}, 400, None, None)]
    for options, expected, output, thinking in cases:
        before = len(received)
        body = dict(model='DeepSeek-V4.1-Flash-1017', messages=[{'role': 'user', 'content': 'Synthetic fixture'}], **options)
        c = http.client.HTTPConnection('127.0.0.1', 4000, timeout=15)
        c.request('POST', '/v1/chat/completions', json.dumps(body),
                  {'Authorization': 'Bearer sk-budget-preview-synthetic', 'Content-Type': 'application/json'})
        r = c.getresponse(); r.read(); status = r.status; c.close()
        assert status == expected, (options, status, expected)
        if expected == 200:
            forwarded = received[-1]
            assert forwarded.get('max_tokens') == output, forwarded
            assert forwarded.get('thinking_budget') == thinking, forwarded
            if output < 32:
                assert forwarded.get('chat_template_kwargs', {}).get('enable_thinking') is False
        else:
            assert len(received) == before, 'rejected request reached backend'
        checks.append({'options': options, 'status': status, 'forwarded_budget':
                       {'max_tokens': output, 'thinking_budget': thinking}})
    print(json.dumps({'passed': True, 'checks': checks, 'real_model_requests': 0}), flush=True)
except BaseException:
    log.flush(); log.seek(0); print(log.read()[-6000:], flush=True)
    raise
finally:
    child.terminate()
    try:
        child.wait(timeout=15)
    except subprocess.TimeoutExpired:
        child.kill(); child.wait()
    server.shutdown()
