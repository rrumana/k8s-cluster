#!/usr/bin/env python3
"""Stream one saved chat request; retain native reasoning usage and phase timings."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--input', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--origin', default='http://127.0.0.1:18888')
parser.add_argument('--key-env', default='VLLM_API_KEY')
parser.add_argument('--deadline', type=int, default=1200)
args = parser.parse_args()
if args.output.exists():
    parser.error('output already exists')
raw = args.input.read_bytes()
body = json.loads(raw)
body.update(stream=True, stream_options={'include_usage': True})
endpoint = urlsplit(args.origin)
connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=args.deadline)
result = {'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
          'input_sha256': hashlib.sha256(raw).hexdigest(),
          'output_budget': body.get('max_tokens', body.get('max_completion_tokens')),
          'thinking_budget': body.get('thinking_budget'), 'reasoning_effort': body.get('reasoning_effort'),
          'reasoning': '', 'content': '', 'usage': None, 'finish_reason': None,
          'first_reasoning_seconds': None, 'first_answer_seconds': None}
started = time.monotonic()
try:
    connection.request('POST', '/v1/chat/completions', json.dumps(body), {
        'Authorization': 'Bearer '+os.environ[args.key_env], 'Content-Type': 'application/json'})
    response = connection.getresponse(); result['status'] = response.status
    if response.status != 200:
        raise RuntimeError(f'HTTP {response.status}: '+response.read(2048).decode(errors='replace'))
    for raw_line in response:
        if time.monotonic()-started > args.deadline:
            raise TimeoutError('total deadline exceeded')
        if not raw_line.startswith(b'data:'):
            continue
        payload = raw_line[5:].strip()
        if payload == b'[DONE]':
            break
        event = json.loads(payload)
        result['request_id'] = event.get('id') or result.get('request_id')
        result['usage'] = event.get('usage') or result['usage']
        for choice in event.get('choices', []):
            delta = choice.get('delta', {})
            for field, target, timing in [('reasoning_content', 'reasoning', 'first_reasoning_seconds'),
                                           ('content', 'content', 'first_answer_seconds')]:
                if delta.get(field):
                    result[target] += delta[field]
                    if result[timing] is None:
                        result[timing] = time.monotonic()-started
                        print(json.dumps({'phase': target, 'seconds': result[timing]}), flush=True)
            result['finish_reason'] = choice.get('finish_reason') or result['finish_reason']
    result['completed'] = bool(result['usage'] and result['content'] and result['finish_reason'] != 'length')
except Exception as error:
    result.update(completed=False, error=f'{type(error).__name__}: {error}')
finally:
    connection.close()
    result['elapsed_seconds'] = time.monotonic()-started
    result['reasoning_chars'] = len(result['reasoning'])
    result['answer_chars'] = len(result['content'])
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        json.dump(result, handle, indent=2); handle.write('\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ['reasoning','content']}), flush=True)
