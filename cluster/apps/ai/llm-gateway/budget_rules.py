"""Request budgets for the local DeepSeek model; no request logging or storage."""
MODEL = 'DeepSeek-V4.1-Flash-1214'
PREVIOUS_MODEL = 'DeepSeek-V4.1-Flash-1017'
MAX_OUTPUT = 131072
# Rank 0 also needs host memory for active streams. Keep the automatic
# Responses reservation below the explicit ceiling on this two-Spark pair.
DEFAULT_RESPONSES_OUTPUT = 65536
DEFAULT_REASONING = 32768
MAX_REASONING = 65536


def _response_extensions(result):
    # LiteLLM drops top-level TensorFold extensions on its native Responses
    # route. extra_body is merged into the final HTTP body after translation.
    extra = result.get('extra_body')
    if extra is not None and not isinstance(extra, dict):
        raise ValueError('extra_body must be an object')
    extra = dict(extra or {})
    if extra.keys() & {'max_output_tokens', 'max_tokens', 'max_completion_tokens', 'reasoning'}:
        raise ValueError('Set the Responses limit and reasoning outside extra_body')
    for name in ('thinking_budget', 'chat_template_kwargs'):
        if name in result:
            if name in extra:
                raise ValueError(f'Specify {name} only once')
            extra[name] = result.pop(name)
    result['extra_body'] = extra
    return extra


def apply_budget(data, *, call_type='acompletion'):
    if data.get('model') not in (MODEL, 'openai/'+MODEL, PREVIOUS_MODEL, 'openai/'+PREVIOUS_MODEL):
        return data
    result = dict(data)
    responses = call_type in ('responses', 'aresponses')
    if responses:
        if any(result.get(name) is not None for name in ('max_tokens', 'max_completion_tokens')):
            raise ValueError('Use max_output_tokens for Responses')
        field = 'max_output_tokens'
        extensions = _response_extensions(result)
        reasoning = result.get('reasoning')
        if reasoning is not None and not isinstance(reasoning, dict):
            raise ValueError('reasoning must be an object')
        effort = result['reasoning'] = dict(reasoning or {})
        effort_field = 'effort'
    elif call_type in ('completion', 'acompletion'):
        limits = [name for name in ('max_tokens', 'max_completion_tokens') if result.get(name) is not None]
        if len(limits) > 1:
            raise ValueError('Specify only one of max_tokens and max_completion_tokens')
        field = limits[0] if limits else 'max_tokens'
        extensions = effort = result
        effort_field = 'reasoning_effort'
    else:
        return data

    total = result.get(field)
    if total is None:
        total = DEFAULT_RESPONSES_OUTPUT if responses else MAX_OUTPUT
    if type(total) is not int or not 1 <= total <= MAX_OUTPUT:
        raise ValueError('Total response budget must be an integer from 1 through 131072')
    result[field] = total
    if effort.get(effort_field) is None:
        effort[effort_field] = 'high'
    explicit = extensions.get('thinking_budget')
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
        effort[effort_field] = 'none'
        kwargs = dict(extensions.get('chat_template_kwargs') or {})
        kwargs['enable_thinking'] = False
        extensions['chat_template_kwargs'] = kwargs
    # Keep a positive cap even when reasoning is off: the template's explicit
    # enable_thinking switch can override effort=none. The engine ignores the
    # cap when thinking is disabled.
    extensions['thinking_budget'] = budget
    # Orchestrators need native usage to carry budgets across tool continuations.
    if not responses and result.get('stream'):
        result['stream_options'] = dict(result.get('stream_options') or {}, include_usage=True)
    return result
