import unittest
from budget_rules import MODEL, PREVIOUS_MODEL, apply_budget


class BudgetRulesTests(unittest.TestCase):
    def test_responses_default_and_provider_extensions(self):
        for model in (MODEL, 'openai/' + MODEL, PREVIOUS_MODEL):
            for stream in (True, False):
                original = dict(model=model, stream=stream, input='test', max_output_tokens=None)
                result = apply_budget(original, call_type='aresponses')
                self.assertEqual(result, dict(original, max_output_tokens=65536,
                                              reasoning={'effort': 'high'},
                                              extra_body={'thinking_budget': 32768}))
                self.assertIsNone(original['max_output_tokens'])

    def test_responses_keep_explicit_limits_and_nested_fields(self):
        for limit in (65536, 131072):
            result = apply_budget(dict(model=MODEL, max_output_tokens=limit), call_type='aresponses')
            self.assertEqual(result['max_output_tokens'], limit)
            self.assertEqual(result['extra_body']['thinking_budget'], 32768)
        original = dict(model=MODEL, input='test', max_output_tokens=65536,
                        reasoning={'effort': 'xhigh', 'summary': 'auto'},
                        extra_body={'other': 'value'}, thinking_budget=16384)
        result = apply_budget(original, call_type='aresponses')
        self.assertEqual(result['max_output_tokens'], 65536)
        self.assertEqual(result['reasoning'], original['reasoning'])
        self.assertEqual(result['extra_body'], {'other': 'value', 'thinking_budget': 16384})
        self.assertNotIn('thinking_budget', result)
        self.assertEqual(original['extra_body'], {'other': 'value'})
        self.assertEqual(apply_budget(result, call_type='aresponses'), result)

    def test_responses_small_budget_and_tiny_probe(self):
        request = dict(model=MODEL, max_output_tokens=1024, reasoning={'effort': 'low'},
                       extra_body={'chat_template_kwargs': {'enable_thinking': True}})
        self.assertEqual(apply_budget(request, call_type='aresponses')['extra_body']['thinking_budget'], 512)
        result = apply_budget(dict(request, max_output_tokens=16), call_type='aresponses')
        self.assertEqual(result['reasoning']['effort'], 'none')
        self.assertFalse(result['extra_body']['chat_template_kwargs']['enable_thinking'])
        self.assertTrue(request['extra_body']['chat_template_kwargs']['enable_thinking'])
        self.assertEqual(request['reasoning']['effort'], 'low')

    def test_responses_reject_conflicts_and_out_of_range_limits(self):
        cases = [{'max_output_tokens': n} for n in (0, -1, True, 1.5, '65536', 131073)]
        cases += [{'max_tokens': 256}, {'max_completion_tokens': 256}, {'reasoning': 'high'},
                  {'extra_body': {'max_output_tokens': 200000}},
                  {'extra_body': {'max_tokens': 131073}},
                  {'extra_body': {'thinking_budget': 65537}},
                  {'max_output_tokens': 256, 'thinking_budget': 241},
                  {'thinking_budget': 16, 'extra_body': {'thinking_budget': 32}}]
        for update in cases:
            with self.subTest(update=update), self.assertRaises(ValueError):
                apply_budget(dict(model=MODEL, **update), call_type='aresponses')

    def test_budget_only_applies_to_supported_routes_and_models(self):
        data = {'model': MODEL}
        self.assertIs(apply_budget(data, call_type='aembedding'), data)
        other = {'model': 'other'}
        self.assertIs(apply_budget(other, call_type='aresponses'), other)
        for route in ('responses', 'aresponses'):
            self.assertEqual(apply_budget(data, call_type=route)['max_output_tokens'], 65536)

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
