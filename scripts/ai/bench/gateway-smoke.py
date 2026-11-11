#!/usr/bin/env python3
"""Run inside the agent proxy's pod. Synthetic protocol checks; no real tools or grading."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import sys
import time
from urllib.parse import urlsplit

MODEL = 'DeepSeek-V4.1-Flash-1017'


def request(origin, key, path, body=None):
    endpoint = urlsplit(origin)
    conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=1800)
    try:
        headers = {'Authorization': 'Bearer '+key, 'Content-Type': 'application/json'}
        conn.request('POST' if body else 'GET', path, json.dumps(body) if body else None, headers)
        response = conn.getresponse()
        data = response.read()
        return response.status, data
    finally:
        conn.close()


def check(origin, key):
    invalid_status, invalid_body = request(origin, 'sk-invalid-synthetic-key-for-auth-probe', '/v1/models')
    # A master-key-only LiteLLM instance returns 400/no_db_connection when an
    # unknown key falls through to virtual-key lookup. The agent boundary uses 401.
    assert invalid_status in (400, 401, 403) and 'error' in json.loads(invalid_body), ('invalid key rejection', invalid_status)
    status, raw = request(origin, key, '/v1/models')
    assert status == 200, ('model discovery', status)
    ids = [m['id'] for m in json.loads(raw)['data']]
    assert MODEL in ids, ids
    common = {'model': MODEL, 'reasoning_effort': 'none', 'temperature': 0, 'max_tokens': 128}
    messages = [{'role': 'user', 'content': 'Call echo with the message protocol-smoke. This is a synthetic protocol test.'}]
    tools = [{'type': 'function', 'function': {'name': 'echo', 'description': 'Return a synthetic message.',
             'parameters': {'type': 'object', 'properties': {'message': {'type': 'string'}}, 'required': ['message']}}}]
    status, raw = request(origin, key, '/v1/chat/completions', dict(common, messages=messages, tools=tools, tool_choice='required'))
    assert status == 200, ('tool response', status, raw[:512])
    first = json.loads(raw)
    assistant = first['choices'][0]['message']
    calls = assistant.get('tool_calls', [])
    assert calls and first['choices'][0]['finish_reason'] == 'tool_calls', first
    for call in calls:
        assert call['function']['name'] == 'echo'
        assert isinstance(json.loads(call['function']['arguments']), dict)
    # Supply a local fixture as the result; no tool is actually executed.
    messages += [assistant]+[{'role': 'tool', 'tool_call_id': c['id'], 'content': 'Synthetic echo result received.'} for c in calls]
    status, raw = request(origin, key, '/v1/chat/completions', dict(common, messages=messages))
    assert status == 200, ('tool continuation', status, raw[:512])
    second = json.loads(raw)
    assert second['choices'][0]['message'].get('content'), second
    status, raw = request(origin, key, '/v1/chat/completions', dict(common,
                          messages=messages[:1], tools=tools, tool_choice='required',
                          stream=True, stream_options={'include_usage': True}))
    assert status == 200, ('streamed tool response', status)
    streamed_calls = {}
    tool_finish = None
    for line in raw.splitlines():
        if not line.startswith(b'data:') or line[5:].strip() == b'[DONE]':
            continue
        event = json.loads(line[5:])
        for choice in event.get('choices', []):
            tool_finish = choice.get('finish_reason') or tool_finish
            for delta in choice.get('delta', {}).get('tool_calls', []):
                call = streamed_calls.setdefault(delta['index'], {'name': '', 'arguments': ''})
                call['name'] += delta.get('function', {}).get('name', '')
                call['arguments'] += delta.get('function', {}).get('arguments', '')
    assert streamed_calls and tool_finish == 'tool_calls', ('streamed tool framing', raw[:512])
    for call in streamed_calls.values():
        assert call['name'] == 'echo' and isinstance(json.loads(call['arguments']), dict)
    status, raw = request(origin, key, '/v1/chat/completions', dict(common, messages=[{'role': 'user', 'content': 'Describe a small web service in two sentences.'}], stream=True, stream_options={'include_usage': True}))
    assert status == 200 and b'data:' in raw and b'[DONE]' in raw, ('SSE', status)
    return {'origin': origin, 'model_ids': ids, 'invalid_key_status': invalid_status,
            'tool_call': first, 'tool_continuation': second,
            'streamed_tool_calls': list(streamed_calls.values()), 'streaming_done': True}


if __name__ == '__main__':
    result = {'accuracy_scoring': False, 'note': 'Synthetic API and tool-message roundtrip only; no external tool execution.', 'checks': []}
    for origin, env in [('http://llm-gateway.ai.svc.cluster.local:4000', 'GATEWAY_MASTER_KEY'), ('http://127.0.0.1:8000', 'AGENT_API_KEY')]:
        result['checks'].append(check(origin, os.environ[env]))
    def concurrent(index):
        status, raw = request('http://127.0.0.1:8000', os.environ['AGENT_API_KEY'], '/v1/chat/completions',
                              {'model': MODEL, 'messages': [{'role': 'system', 'content': f'Independent gateway concurrency probe {index}.'},
                               {'role': 'user', 'content': 'Write a detailed practical guide to tracing latency through a web service. Continue until interrupted.'}],
                               'reasoning_effort': 'none', 'max_tokens': 384, 'temperature': 0})
        data = json.loads(raw)
        assert status == 200 and data.get('usage'), (index, status)
        return {'index': index, 'status': status, 'usage': data['usage']}
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=16) as pool:
        result['concurrent_proxy_requests'] = list(pool.map(concurrent, range(16)))
    result.update(concurrent_elapsed_seconds=time.monotonic()-start, passed=True)
    print(json.dumps(result, indent=2))
