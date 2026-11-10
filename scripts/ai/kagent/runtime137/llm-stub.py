"""Synthetic OpenAI endpoint for the disposable lab; never forwards requests."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import time


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path != '/v1/chat/completions' or request.get('model') != 'synthetic':
            self.send_error(400)
            return
        base = {'id': 'chatcmpl-lab', 'created': int(time.time()), 'model': 'synthetic'}
        self.send_response(200)
        if request.get('stream'):
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for delta, finish in [({'role': 'assistant', 'content': ''}, None),
                                  ({'content': 'LAB_OK'}, None), ({}, 'stop')]:
                chunk = dict(base, object='chat.completion.chunk', choices=[{
                    'index': 0, 'delta': delta, 'finish_reason': finish}])
                self.wfile.write(('data: ' + json.dumps(chunk) + '\n\n').encode())
                self.wfile.flush()
            self.wfile.write(b'data: [DONE]\n\n')
        else:
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(dict(base, object='chat.completion', choices=[{
                'index': 0, 'message': {'role': 'assistant', 'content': 'LAB_OK'},
                'finish_reason': 'stop'}], usage={
                    'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2})).encode())

    def log_message(self, message, *arguments):
        print('synthetic-model-request', self.command, self.path, flush=True)


ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
