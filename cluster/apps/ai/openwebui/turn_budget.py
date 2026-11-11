"""Per-reply DeepSeek budgets. No shared state, prompt logging, or token estimates."""
import copy
import os
import time

MODEL = 'DeepSeek-V4.1-Flash-1017'
FINAL_INSTRUCTION = (
    'This request has reached its reasoning or tool-work allowance. '
    'Stop planning and do not call any more tools. Give your best useful final answer now, '
    'using the information already available. For a difficult coding or research task, '
    'provide a concrete partial solution and clearly identify unresolved or unverified parts. '
    'Do not claim that unperformed tests or research succeeded.'
)
FALLBACK = (
    'I reached this request\'s reasoning or tool-work limit before completing a solution. '
    'I could not produce a verified implementation within that allowance. '
    'Please narrow the task or ask for one specific part of the solution.'
)


def counter(value):
    return value if type(value) is int and value >= 0 else None


def with_usage(form):
    if form.get('stream') and form.get('model', '').removeprefix('openai/') == MODEL:
        form = dict(form)
        form['stream_options'] = dict(form.get('stream_options') or {}, include_usage=True)
    return form


class TurnBudget:
    def __init__(self, form, clock=time.monotonic):
        self.active = form.get('model', '').removeprefix('openai/') == MODEL
        self.total = form.get('max_completion_tokens') or form.get('max_tokens') or 131072
        self.reasoning = form.get('thinking_budget') or min(32768, self.total//2)
        self.max_rounds = int(os.environ.get('DEEPSEEK_TURN_MAX_TOOL_ROUNDS', '12'))
        self.max_seconds = int(os.environ.get('DEEPSEEK_TURN_WORK_SECONDS', '900'))
        self.clock = clock
        self.started = clock()

    def counts(self, usage):
        usage = usage or {}
        # OpenWebUI adds canonical output_tokens across calls. completion_tokens
        # is only the latest call's size; never use that alias for a whole reply.
        total = counter(usage.get('output_tokens'))
        if total is None:
            total = counter(usage.get('completion_tokens'))
        reasoning = counter((usage.get('completion_tokens_details') or {}).get('reasoning_tokens'))
        valid = total is not None and reasoning is not None and not usage.get('incomplete')
        return total or 0, reasoning or 0, valid

    def exhausted(self, usage, rounds):
        if not self.active:
            return False
        total, reasoning, valid = self.counts(usage)
        return (not valid or reasoning >= self.reasoning-16 or total >= self.total-1024
                or rounds >= self.max_rounds or self.clock()-self.started >= self.max_seconds)

    def continuation(self, form, usage):
        if not self.active:
            return form
        result = copy.deepcopy(form)
        total, reasoning, _ = self.counts(usage)
        remaining = self.total-total
        field = 'max_completion_tokens' if 'max_completion_tokens' in result else 'max_tokens'
        result[field] = max(32, remaining-1024)
        result['thinking_budget'] = max(1, min(self.reasoning-reasoning, result[field]-16))
        return with_usage(result)

    def final_request(self, form, usage):
        result = copy.deepcopy(form)
        total, _, valid = self.counts(usage)
        # Missing usage cannot authorize another unlimited sequence of calls.
        remaining = self.total-total if valid else min(self.total, 16384)
        if remaining < 32:
            return None
        result.pop('max_tokens', None)
        result.pop('max_completion_tokens', None)
        result['max_tokens'] = remaining
        result['reasoning_effort'] = 'none'
        result['thinking_budget'] = 1
        result['chat_template_kwargs'] = dict(result.get('chat_template_kwargs') or {}, enable_thinking=False)
        result.pop('tools', None)
        result.pop('parallel_tool_calls', None)
        result['tool_choice'] = 'none'
        messages = result['messages']
        messages.append({'role': 'system', 'content': FINAL_INSTRUCTION})
        result['messages'] = messages
        return with_usage(result)


def close_pending_tools(output):
    """Pair unexecuted calls with honest cancellation results, without running them."""
    handled = {x.get('call_id') for x in output if x.get('type') == 'function_call_output'}
    for item in list(output):
        if item.get('type') != 'function_call' or item.get('call_id') in handled:
            continue
        call_id = item.get('call_id') or item.get('id')
        item['status'] = 'rejected'
        output.append({'type': 'function_call_output', 'id': 'budget_'+str(call_id),
                       'call_id': call_id, 'status': 'completed',
                       'output': [{'type': 'input_text', 'text': 'Not executed: request work allowance exhausted. Produce a final answer.'}]})
        handled.add(call_id)


def ensure_final_answer(output):
    close_pending_tools(output)
    text = ''.join(p.get('text', '') for x in output if x.get('type') == 'message'
                   for p in x.get('content', []) if isinstance(p, dict))
    if not text.strip():
        output.append({'type': 'message', 'id': 'budget_final_notice', 'role': 'assistant',
                       'status': 'completed', 'content': [{'type': 'output_text', 'text': FALLBACK}]})
