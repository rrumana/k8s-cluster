"""Request budgets for the local DeepSeek model; no request logging or storage."""
MODEL = 'DeepSeek-V4.1-Flash-1214'
PREVIOUS_MODEL = 'DeepSeek-V4.1-Flash-1017'
MAX_OUTPUT = 131072
DEFAULT_REASONING = 32768
MAX_REASONING = 65536


def apply_budget(data):
    if data.get('model') not in (MODEL, 'openai/'+MODEL, PREVIOUS_MODEL, 'openai/'+PREVIOUS_MODEL):
        return data
    result = dict(data)
    limits = [name for name in ('max_tokens', 'max_completion_tokens') if result.get(name) is not None]
    if len(limits) > 1:
        raise ValueError('Specify only one of max_tokens and max_completion_tokens')
    field = limits[0] if limits else 'max_tokens'
    total = result.get(field, MAX_OUTPUT)
    if total is None:
        total = MAX_OUTPUT
    if type(total) is not int or not 1 <= total <= MAX_OUTPUT:
        raise ValueError('Total response budget must be an integer from 1 through 131072')
    result[field] = total
    if result.get('reasoning_effort') is None:
        result['reasoning_effort'] = 'high'
    explicit = result.get('thinking_budget')
    if explicit is not None:
        if type(explicit) is not int or not 1 <= explicit <= MAX_REASONING:
            raise ValueError('thinking_budget must be an integer from 1 through 65536')
        if explicit > total-16:
            raise ValueError('thinking_budget must leave at least 16 tokens for the answer')
        budget = explicit
    else:
        budget = min(DEFAULT_REASONING, max(1, total//2))
    # Tiny title/health probes cannot fit a think block and a useful answer.
    if total < 32:
        result['reasoning_effort'] = 'none'
        kwargs = dict(result.get('chat_template_kwargs') or {})
        kwargs['enable_thinking'] = False
        result['chat_template_kwargs'] = kwargs
    # Keep a positive cap even when reasoning is off: the template's explicit
    # enable_thinking switch can override effort=none. The engine ignores the
    # cap when thinking is disabled.
    result['thinking_budget'] = budget
    # Orchestrators need native usage to carry budgets across tool continuations.
    if result.get('stream'):
        result['stream_options'] = dict(result.get('stream_options') or {}, include_usage=True)
    return result
