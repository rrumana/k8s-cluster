#!/usr/bin/env python3
"""Inside the agent proxy pod, accept one saved fixture on stdin; never execute tools."""
import http.client
import json
import os
import time
import sys

fixture = json.load(sys.stdin)
body = {'model': 'DeepSeek-V4.1-Flash-1017', 'messages': fixture['messages'],
        'max_tokens': 64, 'reasoning_effort': 'none', 'temperature': 0,
        'top_p': 1, 'seed': 1234, 'stream': True, 'stream_options': {'include_usage': True}}
encoded = json.dumps(body).encode()
connection = http.client.HTTPConnection('127.0.0.1', 8000, timeout=1200)
started = time.monotonic()
first = None
usage = None
content = ''
try:
    connection.request('POST', '/v1/chat/completions', encoded, {
        'Authorization': 'Bearer '+os.environ['AGENT_API_KEY'], 'Content-Type': 'application/json'})
    response = connection.getresponse()
    assert response.status == 200, ('large request', response.status, response.read(2048))
    for raw in response:
        if not raw.startswith(b'data:') or raw[5:].strip() == b'[DONE]':
            continue
        event = json.loads(raw[5:])
        usage = event.get('usage') or usage
        for choice in event.get('choices', []):
            delta = choice.get('delta', {})
            if delta.get('content') or delta.get('reasoning_content'):
                first = first or time.monotonic()
            content += delta.get('content') or ''
    assert usage and usage['prompt_tokens'] >= 1000000 and content
    print(json.dumps({'passed': True, 'accuracy_scoring': False,
                      'path': 'agent proxy -> production gateway -> TensorFold',
                      'request_body_bytes': len(encoded), 'usage': usage,
                      'ttft_seconds': first-started, 'elapsed_seconds': time.monotonic()-started,
                      'output': content}, indent=2))
finally:
    connection.close()
