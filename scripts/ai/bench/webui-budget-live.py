"""Live-model check of OpenWebUI's patched orchestration, without saved chats.

Run inside the UI image. Launcher supplies LIVE_FORM, a saved synthetic request.
The echo tool is a local fixture. No real tool, memory, or user data is accessed.
Output includes generated text; keep it private when supplying a private prompt.
"""
import asyncio
import copy
import http.client
import json
import os
import time
from types import SimpleNamespace

from starlette.responses import StreamingResponse
import open_webui.utils.middleware as middleware

started = time.monotonic()
phases = []
executed = []
events = []


async def noop(*args, **kwargs):
    return None


async def config(key):
    return False


async def emit(event):
    events.append(event)


async def tool(form, metadata, caller, call):
    executed.append(call['name'])
    return {}, 'synthetic echo fixture returned', {}, 'builtin', False


async def process(*args, **kwargs):
    return args[2], [], []


async def generate(request, form, user, **kwargs):
    body = copy.deepcopy(form)
    body.pop('metadata', None)
    phase = {'reasoning_effort': body.get('reasoning_effort'), 'thinking_budget': body.get('thinking_budget'),
             'max_tokens': body.get('max_tokens', body.get('max_completion_tokens')),
             'tools_enabled': bool(body.get('tools')), 'tool_choice': body.get('tool_choice'),
             'usage': None, 'finish_reason': None, 'reasoning_chars': 0, 'answer_chars': 0}
    if body.get('reasoning_effort') == 'none':
        assert not body.get('tools') and body['tool_choice'] == 'none'
        assert body['chat_template_kwargs']['enable_thinking'] is False
    phases.append(phase)
    connection = http.client.HTTPConnection('llm-gateway.ai.svc.cluster.local', 4000, timeout=1200)
    connection.request('POST', '/v1/chat/completions', json.dumps(body), {
        'Authorization': 'Bearer '+os.environ['OPENAI_API_KEY'], 'Content-Type': 'application/json'})
    response = connection.getresponse()
    if response.status != 200:
        error = response.read(1024).decode(errors='replace'); connection.close()
        raise RuntimeError(f'HTTP {response.status}: {error}')
    async def stream():
        try:
            for line in response:
                if line.startswith(b'data:') and line[5:].strip() != b'[DONE]':
                    event = json.loads(line[5:])
                    phase['request_id'] = event.get('id') or phase.get('request_id')
                    phase['usage'] = event.get('usage') or phase['usage']
                    for choice in event.get('choices', []):
                        phase['finish_reason'] = choice.get('finish_reason') or phase['finish_reason']
                        delta = choice.get('delta', {})
                        phase['reasoning_chars'] += len(delta.get('reasoning_content') or '')
                        if delta.get('content'):
                            phase['answer_chars'] += len(delta['content'])
                            phase.setdefault('first_answer_seconds', time.monotonic()-started)
                yield line
                await asyncio.sleep(0)
        finally:
            connection.close()
    return StreamingResponse(stream(), media_type='text/event-stream')


async def main():
    # A subprocess-local one-round limit makes the live boundary test quick.
    # Production keeps its independently configured twelve-round guard.
    os.environ['DEEPSEEK_TURN_MAX_TOOL_ROUNDS'] = '1'
    form = middleware.with_usage(LIVE_FORM)
    middleware.ENABLE_FUNCTIONS = False
    middleware.get_system_oauth_token = noop
    middleware.Config.get = config
    middleware.publish_chat_finished_event = noop
    middleware.outlet_filter_handler = noop
    middleware.background_tasks_handler = noop
    middleware.log_model_usage = lambda *args: None
    middleware.resolve_tool_call = lambda *args: None
    middleware.terminal_event_handler = noop
    middleware.generate_chat_completion = generate
    middleware.execute_tool_call = tool
    middleware.process_tool_result = process
    request = SimpleNamespace(state=SimpleNamespace(internal=True),
                              app=SimpleNamespace(state=SimpleNamespace(redis=None, MODELS={})))
    user = SimpleNamespace(id='synthetic-budget-test', role='admin')
    ctx = {'request': request, 'form_data': form, 'user': user,
           'model': {'id': LIVE_FORM['model'], 'info': {'meta': {'capabilities': {'citations': False}}}},
           'metadata': {'message_id': 'synthetic-live-budget', 'tools': {}, 'params': {}},
           'events': [], 'event_emitter': emit, 'event_caller': None, 'assistant_message': None, 'tasks': {}}
    initial = await generate(request, form, user)
    await middleware.streaming_chat_response_handler(initial, ctx)
    answer = ctx.get('assistant_message', {}).get('content')
    assert answer, 'no final output'
    assert len(phases) <= 3 and len(executed) <= 1, (len(phases), executed)
    assert phases[-1]['reasoning_effort'] == 'none', phases
    assert phases[-1]['usage']['completion_tokens_details']['reasoning_tokens'] == 0
    assert phases[-1]['answer_chars'] > 0 and phases[-1]['finish_reason'] == 'stop'
    assert all(p['usage'] for p in phases), 'missing streamed usage'
    print(json.dumps({'passed': True, 'elapsed_seconds': time.monotonic()-started, 'phases': phases,
                      'executed_synthetic_tools': executed, 'answer': answer,
                      'cumulative_usage': ctx['assistant_message'].get('usage'),
                      'scope': 'Real model and patched UI orchestrator; subprocess-local one-round guard, synthetic echo tool, no saved chat mutation.'}, indent=2))


asyncio.run(main())
