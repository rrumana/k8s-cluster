#!/usr/bin/env python3
"""Run via stdin in the Kagent model-proxy pod; synthetic live budget checks.

Credentials stay in the pod environment. This checks API behavior and short
concurrent requests, not maximum-context residency or broad model accuracy.
"""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import time

MODEL = 'DeepSeek-V4.1-Flash-1017'
PROMPT = 'Explain the equivalence between a two-input XOR truth table and its CNF encoding. Be concise.'


def request(host, port, key, options):
    connection = http.client.HTTPConnection(host, port, timeout=600)
    started = time.monotonic()
    try:
        connection.request('POST', '/v1/chat/completions', json.dumps(dict(model=MODEL, **options)),
                           {'Authorization': 'Bearer '+key, 'Content-Type': 'application/json'})
        response = connection.getresponse()
        raw = response.read()
        return response.status, raw, time.monotonic()-started
    finally:
        connection.close()


def run():
    paths = [('gateway', 'llm-gateway.ai.svc.cluster.local', 4000, os.environ['GATEWAY_MASTER_KEY']),
             ('agent', '127.0.0.1', 8000, os.environ['AGENT_API_KEY'])]
    receipt = {'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'checks': []}
    for name, host, port, key in paths:
        for case, extra in [('default', {}), ('extended', {'max_tokens': 131072}),
                            ('forced_closure', {'max_tokens': 1024, 'thinking_budget': 64}),
                            ('too_large', {'max_tokens': 131073})]:
            options = dict(messages=[{'role': 'user', 'content': PROMPT}], temperature=0, **extra)
            status, raw, elapsed = request(host, port, key, options)
            response = json.loads(raw)
            row = {'path': name, 'case': case, 'status': status, 'elapsed_seconds': elapsed}
            if case == 'too_large':
                assert status == 400, row
            else:
                choice = response['choices'][0]
                usage = response['usage']
                assert status == 200 and choice['finish_reason'] == 'stop' and choice['message'].get('content'), row
                reasoning = usage.get('completion_tokens_details', {}).get('reasoning_tokens')
                assert reasoning and (case != 'forced_closure' or 64 <= reasoning <= 68), (row, usage)
                row.update(request_id=response['id'], usage=usage, finish_reason=choice['finish_reason'])
            receipt['checks'].append(row)

    # High-effort streamed tool call and tool-result continuation with the agent profile.
    name, host, port, key = paths[1]
    messages = [{'role': 'user', 'content': 'Call echo with message budget-smoke. This is a synthetic tool test.'}]
    tools = [{'type': 'function', 'function': {'name': 'echo', 'description': 'Return a synthetic string.',
              'parameters': {'type': 'object', 'properties': {'message': {'type': 'string'}}, 'required': ['message']}}}]
    status, raw, elapsed = request(host, port, key, dict(messages=messages, tools=tools, tool_choice='required',
                                thinking_budget=128, stream=True, stream_options={'include_usage': True}, temperature=0))
    assert status == 200
    calls = {}; finish = None; usage = None; request_id = None
    for line in raw.splitlines():
        if not line.startswith(b'data:') or line[5:].strip() == b'[DONE]':
            continue
        event = json.loads(line[5:]); request_id = event.get('id') or request_id
        usage = event.get('usage') or usage
        for choice in event.get('choices', []):
            finish = choice.get('finish_reason') or finish
            for delta in choice.get('delta', {}).get('tool_calls', []):
                call = calls.setdefault(delta['index'], {'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''}})
                call['id'] += delta.get('id', '')
                for field in ('name', 'arguments'):
                    call['function'][field] += delta.get('function', {}).get(field, '')
    assert calls and finish == 'tool_calls' and usage, (status, finish, usage)
    for call in calls.values():
        assert call['function']['name'] == 'echo'
        assert json.loads(call['function']['arguments'])['message'] == 'budget-smoke'
    messages += [{'role': 'assistant', 'content': None, 'tool_calls': list(calls.values())}]
    messages += [{'role': 'tool', 'tool_call_id': c['id'], 'content': 'budget-smoke'} for c in calls.values()]
    receipt['checks'].append({'path': 'agent', 'case': 'streamed_tool', 'status': status, 'elapsed_seconds': elapsed,
                              'request_id': request_id, 'usage': usage, 'finish_reason': finish})
    status, raw, elapsed = request(host, port, key, dict(messages=messages, temperature=0))
    response = json.loads(raw)
    assert status == 200 and response['choices'][0]['message'].get('content') and response['choices'][0]['finish_reason'] == 'stop'
    receipt['checks'].append({'path': 'agent', 'case': 'tool_continuation', 'status': status, 'elapsed_seconds': elapsed,
                              'request_id': response['id'], 'usage': response['usage'], 'finish_reason': 'stop'})

    def concurrent(index):
        messages = [{'role': 'system', 'content': f'Independent synthetic budget probe {index}.'},
                    {'role': 'user', 'content': 'Write roughly 250 words explaining a practical way to trace latency in a small web service.'}]
        status, raw, elapsed = request(host, port, key, dict(messages=messages, temperature=0))
        response = json.loads(raw)
        assert status == 200 and response['choices'][0]['finish_reason'] == 'stop' and response['choices'][0]['message'].get('content')
        return {'index': index, 'status': status, 'elapsed_seconds': elapsed, 'request_id': response['id'], 'usage': response['usage']}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=16) as executor:
        receipt['concurrent_agent_requests'] = list(executor.map(concurrent, range(16)))
    receipt.update(concurrent_elapsed_seconds=time.monotonic()-started, passed=True,
                   capacity_scope='16 short-input high-effort requests with default 64K total / 16K thinking; maximum-context residency was not retested.')
    print(json.dumps(receipt, indent=2))


if __name__ == '__main__':
    run()
