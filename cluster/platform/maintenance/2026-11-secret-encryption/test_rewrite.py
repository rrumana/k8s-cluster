import copy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('rewrite', Path(__file__).with_name('rewrite.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def secret(version='1', value='synthetic-private-value'):
    return {'apiVersion': 'v1', 'kind': 'Secret',
            'metadata': {'name': 'example', 'namespace': 'default', 'uid': 'original', 'resourceVersion': version},
            'data': {'password': value}, 'type': 'Opaque', 'immutable': True}


class RewriteTests(unittest.TestCase):
    def test_conflict_reloads_latest_content_instead_of_reverting_a_rotation(self):
        writes = []
        objects = [secret(), secret('2', 'rotated-private-value')]
        class API:
            def request(self, method, path, value=None):
                if method == 'GET':
                    return copy.deepcopy(objects.pop(0))
                writes.append(copy.deepcopy(value))
                if len(writes) == 1:
                    raise module.APIError(409)
                return copy.deepcopy(value)
        with patch.object(module.time, 'sleep'):
            self.assertEqual(module.rewrite_one(API(), secret()['metadata']), 'rewritten')
        self.assertEqual(writes[-1]['metadata']['resourceVersion'], '2')
        self.assertEqual(writes[-1]['data']['password'], 'rotated-private-value')
        self.assertTrue(writes[-1]['immutable'])

    def test_replacement_and_deleted_objects_are_not_updated(self):
        class API:
            def request(self, method, path, value=None):
                self_method = method
                assert self_method == 'GET'
                obj = secret()
                obj['metadata']['uid'] = 'replacement'
                return obj
        self.assertEqual(module.rewrite_one(API(), secret()['metadata']), 'replaced')
        class Gone:
            def request(self, *args):
                raise module.APIError(404)
        self.assertEqual(module.rewrite_one(Gone(), secret()['metadata']), 'deleted')

    def test_unexpected_content_mutation_is_rejected_without_disclosing_values(self):
        class API:
            def request(self, method, path, value=None):
                return secret(value='unexpected-private-value') if method == 'PUT' else secret()
        with self.assertRaises(RuntimeError) as result:
            module.rewrite_one(API(), secret()['metadata'])
        self.assertNotIn('private-value', str(result.exception))

    def test_pagination_processes_all_pages(self):
        requested = []
        class API:
            def request(self, method, path, value=None):
                requested.append(path)
                if '?limit=' in path:
                    return {'metadata': {'continue': 'next/page' if len(requested) == 1 else ''}, 'items': [secret()]}
                return copy.deepcopy(value) if method == 'PUT' else secret()
        result = module.run(API())
        self.assertEqual(result['results'], {'rewritten': 2})
        self.assertTrue(any('continue=next%2Fpage' in path for path in requested))


if __name__ == '__main__':
    unittest.main()
