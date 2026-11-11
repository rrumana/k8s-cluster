import unittest
from budget_rules import MODEL, apply_budget


class BudgetRulesTests(unittest.TestCase):
    def test_chat_defaults_reserve_answer_room(self):
        result = apply_budget({'model': MODEL})
        self.assertEqual((result['max_tokens'], result['thinking_budget'], result['reasoning_effort']),
                         (131072, 32768, 'high'))

    def test_agent_explicit_budget_is_preserved(self):
        result = apply_budget({'model': MODEL, 'max_tokens': 65536, 'thinking_budget': 16384})
        self.assertEqual((result['max_tokens'], result['thinking_budget']), (65536, 16384))

    def test_small_explicit_output_gets_smaller_thinking_default(self):
        self.assertEqual(apply_budget({'model': MODEL, 'max_tokens': 1024})['thinking_budget'], 512)

    def test_completion_alias_does_not_create_two_limits(self):
        result = apply_budget({'model': MODEL, 'max_completion_tokens': 65536})
        self.assertNotIn('max_tokens', result)

    def test_off_mode_preserved_and_tiny_probe_forces_template_off(self):
        result = apply_budget({'model': MODEL, 'max_tokens': 64, 'reasoning_effort': 'none'})
        self.assertEqual(result['reasoning_effort'], 'none')
        result = apply_budget({'model': MODEL, 'max_tokens': 8, 'chat_template_kwargs': {'enable_thinking': True}})
        self.assertFalse(result['chat_template_kwargs']['enable_thinking'])

    def test_invalid_budgets_are_rejected(self):
        for update in [{'max_tokens': 131073}, {'max_tokens': True},
                       {'thinking_budget': 0}, {'thinking_budget': True},
                       {'max_tokens': 1024, 'thinking_budget': 1024},
                       {'max_tokens': 1024, 'max_completion_tokens': 1024}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                apply_budget(dict(model=MODEL, **update))

    def test_preserves_payload_and_other_models(self):
        original = {'model': MODEL, 'messages': [{'role': 'user', 'content': 'fixture'}],
                    'tools': [{'type': 'function'}], 'stream': True}
        result = apply_budget(original)
        self.assertEqual(result['messages'], original['messages'])
        self.assertEqual(result['tools'], original['tools'])
        self.assertNotIn('thinking_budget', original)
        other = {'model': 'another-model'}
        self.assertIs(apply_budget(other), other)

    def test_streaming_always_requests_usage_for_turn_accounting(self):
        result = apply_budget({'model': MODEL, 'stream': True, 'stream_options': {'include_usage': False}})
        self.assertTrue(result['stream_options']['include_usage'])


if __name__ == '__main__':
    unittest.main()
