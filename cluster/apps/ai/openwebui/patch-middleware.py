"""Apply the bounded DeepSeek tool-loop overlay to the pinned upstream source."""
import argparse
import ast
import hashlib
from pathlib import Path

SOURCE_SHA256 = '4690426bc77f0626cfe5781f333a7fa05725d6d21b7f4cbbe6c192124854b602'


def patch(source):
    if hashlib.sha256(source.encode()).hexdigest() != SOURCE_SHA256:
        raise ValueError('OpenWebUI middleware changed; review and requalify the turn-budget overlay')
    def replace(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError('Expected one middleware patch anchor')
        source = source.replace(old, new)
    replace('import ast\n', 'import ast\nfrom open_webui.utils.turn_budget import TurnBudget, close_pending_tools, ensure_final_answer, with_usage\n')
    replace('    return form_data, metadata, events, False\n',
            '    return with_usage(form_data), metadata, events, False\n')
    replace('            finish_reason = None\n', '            turn_budget = TurnBudget(form_data)\n            finish_reason = None\n')
    anchor = '                output_start = len(prior_output)\n                try:\n                    current_usage = await stream_body_handler(response, form_data)'
    finalizer = '''                budget_finalized = False

                async def finish_budgeted_reply():
                    nonlocal prior_output, output, output_start, current_usage, budget_finalized
                    budget_finalized = True
                    # Preserve all completed work and correctly pair pending tool calls.
                    snapshot = list(full_output())
                    close_pending_tools(snapshot)
                    final_messages = [*form_data['messages'], *convert_output_to_messages(
                        strip_tool_images(snapshot, model), raw=True,
                        reasoning_format=get_reasoning_format(model), flatten_tool_images=True)]
                    final_form = turn_budget.final_request(
                        {**form_data, 'messages': final_messages, 'stream': True, 'metadata': metadata}, usage)
                    prior_output, output = snapshot, []
                    output_start = len(prior_output)
                    if final_form is not None:
                        try:
                            final_response = await generate_chat_completion(
                                request, normalize_messages_for_model(final_form), user, bypass_system_prompt=True)
                            if isinstance(final_response, StreamingResponse):
                                try:
                                    current_usage = await stream_body_handler(final_response, final_form)
                                finally:
                                    log_model_usage(request, user, form_data['model'], current_usage)
                                    if final_response.background:
                                        await final_response.background()
                        except Exception:
                            # Never replace exhausted work with another reasoning/tool loop.
                            log.warning('DeepSeek budget final-answer request failed')
                    ensure_final_answer(output)
                    tool_calls.clear()
                    await emit_output()

                output_start = len(prior_output)
                try:
                    current_usage = await stream_body_handler(response, form_data)'''
    replace(anchor, finalizer)
    replace('''                    tool_call_iterations += 1

                    # Resolve dispatch''', '''                    if turn_budget.exhausted(usage, tool_call_iterations):
                        await finish_budgeted_reply()
                        break
                    tool_call_iterations += 1

                    # Resolve dispatch''')
    replace('''                        new_form_data = normalize_messages_for_model(new_form_data)

                        res = await generate_chat_completion(''', '''                        new_form_data = normalize_messages_for_model(new_form_data)
                        new_form_data = turn_budget.continuation(new_form_data, usage)

                        res = await generate_chat_completion(''')
    replace('''                if (
                    max_tool_call_iterations is not None
                    and tool_calls''', '''                if turn_budget.active and not budget_finalized and (
                    tool_calls or not get_output_text(full_output()).strip()
                ):
                    await finish_budgeted_reply()

                if (
                    max_tool_call_iterations is not None
                    and tool_calls''')
    ast.parse(source)
    return source


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(patch(args.source.read_text()))
