"""Exercise the patched upstream stream/tool orchestrator inside its pinned image.

Run in an OpenWebUI container using stdin; every model response and tool is
synthetic. Application DB, auth and user state are unused.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

source_dir = Path('/app/backend/open_webui/utils')
TURN_BUDGET_SOURCE = (source_dir / 'turn_budget.py').read_text()
PATCHED_MIDDLEWARE_SOURCE = (source_dir / 'middleware.py').read_text()

budget_module = ModuleType('open_webui.utils.turn_budget')
exec(TURN_BUDGET_SOURCE, budget_module.__dict__)
sys.modules[budget_module.__name__] = budget_module
import open_webui.utils.middleware as middleware
exec(PATCHED_MIDDLEWARE_SOURCE, middleware.__dict__)
from starlette.responses import StreamingResponse


async def noop(*args, **kwargs):
    return None


async def config(key):
    return False


middleware.ENABLE_FUNCTIONS = False
middleware.get_system_oauth_token = noop
middleware.Config.get = config
middleware.publish_chat_finished_event = noop
middleware.outlet_filter_handler = noop
middleware.background_tasks_handler = noop
middleware.log_model_usage = lambda *args: None
middleware.resolve_tool_call = lambda *args: None
middleware.terminal_event_handler = noop


def response(reasoning, tool=False, answer=None, measured=True, completion=None):
    async def stream():
        delta = {'reasoning_content': 'synthetic reasoning'} if reasoning else {}
        if tool:
            delta['tool_calls'] = [{'index': 0, 'id': 'call_fixture_'+str(counter[0]), 'type': 'function',
                                   'function': {'name': 'echo', 'arguments': '{"message":"fixture"}'}}]
        if answer:
            delta['content'] = answer
        yield 'data: '+json.dumps({'id': 'synthetic', 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]})+'\n\n'
        event = {'id': 'synthetic', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls' if tool else 'stop'}]}
        if measured:
            event['usage'] = {'prompt_tokens': 10, 'completion_tokens': completion or reasoning+20,
                              'total_tokens': 10+(completion or reasoning+20),
                              'completion_tokens_details': {'reasoning_tokens': reasoning}}
        yield 'data: '+json.dumps(event)+'\n\n'
        yield 'data: [DONE]\n\n'
    return StreamingResponse(stream(), media_type='text/event-stream')


counter = [0]


async def check(name, initial, replies, expected_tools, expected_final, rounds=12):
    os.environ['DEEPSEEK_TURN_MAX_TOOL_ROUNDS'] = str(rounds)
    events = []; requests = []; executed = []
    async def emit(event):
        events.append(event)
    async def generate(request, form, user, **kwargs):
        requests.append(form)
        assert form.get('stream_options', {}).get('include_usage') is True
        counter[0] += 1
        if form.get('reasoning_effort') == 'none':
            assert not form.get('tools') and form['tool_choice'] == 'none'
            assert form['chat_template_kwargs']['enable_thinking'] is False
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return response(**reply)
    async def tool(form, metadata, caller, call):
        executed.append(call['name'])
        return {}, 'synthetic tool result', {}, 'builtin', False
    async def process(*args, **kwargs):
        return args[2], [], []
    middleware.generate_chat_completion = generate
    middleware.execute_tool_call = tool
    middleware.process_tool_result = process
    ctx = {'request': SimpleNamespace(state=SimpleNamespace(internal=True),
                                     app=SimpleNamespace(state=SimpleNamespace(redis=None, MODELS={}))),
           'form_data': {'model': budget_module.MODEL, 'stream': True,
                         'messages': [{'role': 'user', 'content': 'synthetic bounded task'}]},
           'user': SimpleNamespace(id='synthetic-budget-test', role='admin'),
           'model': {'id': budget_module.MODEL, 'info': {'meta': {'capabilities': {'citations': False}}}},
           'metadata': {'message_id': 'synthetic-'+name, 'tools': {}, 'params': {}},
           'events': [], 'event_emitter': emit, 'event_caller': None, 'assistant_message': None, 'tasks': {}}
    await middleware.streaming_chat_response_handler(response(**initial), ctx)
    assert len(executed) == expected_tools, (name, executed)
    assert not replies, (name, 'not all replies used', len(replies))
    final_count = sum(x.get('reasoning_effort') == 'none' for x in requests)
    assert final_count == expected_final, (name, final_count)
    assert ctx.get('assistant_message', {}).get('content'), (name, 'no final answer', events[-1:])
    assert not any(x['type'] == 'chat:message:error' for x in events), (name, 'unexpected UI error')
    return {'case': name, 'passed': True, 'executed_tools': len(executed), 'followup_model_calls': len(requests),
            'final_answer_calls': final_count, 'usage': ctx['assistant_message'].get('usage'),
            'continuation_thinking_budgets': [x.get('thinking_budget') for x in requests],
            'nonempty_answer': True}


async def main():
    cases = []
    cases.append(await check('reasoning_exhausted_before_tool_execution', {'reasoning': 32769, 'tool': True},
                             [{'reasoning': 0, 'answer': 'Useful final answer.'}], 0, 1))
    cases.append(await check('missing_usage_finishes_safely', {'reasoning': 100, 'tool': True, 'measured': False},
                             [{'reasoning': 0, 'answer': 'Useful final answer.'}], 0, 1))
    cases.append(await check('two_tool_rounds_then_final_answer', {'reasoning': 10, 'tool': True},
                             [{'reasoning': 10, 'tool': True}, {'reasoning': 10, 'tool': True},
                              {'reasoning': 0, 'answer': 'Partial solution with unresolved details.'}], 2, 1, rounds=2))
    cases.append(await check('model_ignores_no_tools_finalization', {'reasoning': 32769, 'tool': True},
                             [{'reasoning': 0, 'tool': True}], 0, 1))
    cases.append(await check('final_model_request_fails', {'reasoning': 32769, 'tool': True},
                             [RuntimeError('synthetic backend failure')], 0, 1))
    cases.append(await check('empty_answer_without_tool_calls', {'reasoning': 32769},
                             [{'reasoning': 0, 'answer': 'Concrete partial answer.'}], 0, 1))
    cases.append(await check('ordinary_answer_unchanged', {'reasoning': 10, 'answer': 'Normal answer.'}, [], 0, 0))
    cases.append(await check('output_budget_exhausted_uses_notice', {'reasoning': 32769, 'tool': True, 'completion': 131072}, [], 0, 0))
    print(json.dumps({'passed': True, 'real_model_or_tool_requests': 0, 'cases': cases}, indent=2))


asyncio.run(main())
