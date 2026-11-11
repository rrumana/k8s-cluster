import unittest
from turn_budget import MODEL, TurnBudget, close_pending_tools, ensure_final_answer, with_usage


def usage(output, reasoning, **extra):
    return dict(output_tokens=output, completion_tokens_details={'reasoning_tokens': reasoning}, **extra)


class BudgetTests(unittest.TestCase):
    def test_ui_requests_usage_before_calling_gateway(self):
        result = with_usage({'model': MODEL, 'stream': True})
        self.assertTrue(result['stream_options']['include_usage'])
        self.assertNotIn('stream_options', with_usage({'model': 'another-model', 'stream': True}))

    def test_cumulative_counts_reduce_both_budgets(self):
        budget = TurnBudget({'model': MODEL})
        form = budget.continuation({'model': MODEL}, usage(10000, 9000, completion_tokens=100))
        self.assertEqual(form['thinking_budget'], 23768)
        self.assertEqual(form['max_tokens'], 120048)

    def test_spent_budget_and_missing_accounting_force_finalization(self):
        budget = TurnBudget({'model': MODEL})
        for value in (usage(33000, 32769), usage(131000, 100), {},
                      usage(100, 50, incomplete=True), {'output_tokens': 100}):
            self.assertTrue(budget.exhausted(value, 0))
        self.assertFalse(budget.exhausted(usage(100, 50), 0))

    def test_tool_round_and_elapsed_guards(self):
        now = [0]
        budget = TurnBudget({'model': MODEL}, clock=lambda: now[0])
        self.assertTrue(budget.exhausted(usage(100, 50), budget.max_rounds))
        now[0] = 901
        self.assertTrue(budget.exhausted(usage(100, 50), 1))

    def test_finalization_disables_thinking_and_tools(self):
        budget = TurnBudget({'model': MODEL})
        original = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'fixture'}],
                    'tools': [{'type': 'function'}], 'tool_choice': 'required', 'max_tokens': 131072,
                    'chat_template_kwargs': {'enable_thinking': True}}
        final = budget.final_request(original, usage(33000, 32769))
        self.assertEqual(final['reasoning_effort'], 'none')
        self.assertFalse(final['chat_template_kwargs']['enable_thinking'])
        self.assertNotIn('tools', final)
        self.assertEqual(final['tool_choice'], 'none')
        self.assertEqual(final['max_tokens'], 98072)
        self.assertIn('tools', original)
        self.assertEqual(len(original['messages']), 1)

    def test_no_more_inference_when_output_is_exhausted(self):
        self.assertIsNone(TurnBudget({'model': MODEL}).final_request({'messages': []}, usage(131072, 32768)))

    def test_noncompliant_final_call_gets_paired_cancellation_and_notice(self):
        output = [{'type': 'function_call', 'call_id': 'fixture', 'name': 'echo', 'status': 'completed'}]
        ensure_final_answer(output)
        self.assertEqual(output[0]['status'], 'rejected')
        self.assertEqual(output[1]['call_id'], 'fixture')
        self.assertTrue(output[2]['content'][0]['text'])
        close_pending_tools(output)
        self.assertEqual(len(output), 3)

    def test_other_models_unaffected_and_replies_independent(self):
        self.assertFalse(TurnBudget({'model': 'another-model'}).exhausted({}, 999))
        budget = TurnBudget({'model': MODEL})
        self.assertTrue(budget.exhausted(usage(33000, 32769), 0))
        self.assertFalse(TurnBudget({'model': MODEL}).exhausted(usage(100, 10), 0))


if __name__ == '__main__':
    unittest.main()
