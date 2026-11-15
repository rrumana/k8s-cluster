"""No cluster/model requests: private fixtures and loopback admission recovery."""
import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

spec = importlib.util.spec_from_file_location('housing_benchmark', Path(__file__).with_name('housing-benchmark.py'))
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def fixture():
    qa = [{'id': str(i), 'created_at': str(i), 'revision': i, 'questions': [f'Question {i}?'], 'answer': f'  Exact answer {i}\n', 'answered_at': str(i)} for i in (1, 2, 3)]
    qa.append({'id': '4', 'created_at': '4', 'revision': 4, 'questions': ['Basement area?', 'Bathroom count?'], 'answer': None, 'answered_at': None})
    return {'runs': [{'id': benchmark.ORIGINAL, 'state': {'request': {'brief': 'Original exact brief\nwith spacing. '}, 'status': 'cancelled'}, 'clarifications': qa}]}


class Tests(unittest.TestCase):
    def test_exact_answers_unknowns_and_no_live_side_effect(self):
        prepared = benchmark.prepare(fixture())
        self.assertTrue(prepared['request']['brief'].startswith('Original exact brief\nwith spacing. '))
        for row in fixture()['runs'][0]['clarifications'][:3]:
            self.assertIn(row['answer'], prepared['request']['brief'])
            self.assertIn(row['questions'][0], prepared['request']['brief'])
        self.assertIn('Basement area?', prepared['request']['brief'])
        self.assertIn('Bathroom count?', prepared['request']['brief'])
        self.assertIn('Do not invent answers or numeric ranges.', prepared['request']['brief'])
        self.assertEqual(prepared['request']['profile']['fanout'], 4)
        self.assertTrue(prepared['request']['incremental'])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'private.json'
            benchmark.private_write(path, prepared)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text()), prepared)

    def test_lost_http_response_reuses_one_durable_identity_and_concurrent_replay(self):
        records = {}
        creates = []
        titles = []
        lose_first = [True]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['content-length'])))
                if self.path == '/runs':
                    key = self.headers['idempotency-key']
                    creates.append((key, body))
                    record = records.setdefault(key, {'id': '11111111-1111-4111-8111-111111111111'})
                    if lose_first[0]:
                        lose_first[0] = False
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.connection.close()
                        return
                else:
                    titles.append(body)
                    record = {}
                encoded = json.dumps(record).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        def client(method, path, payload=None, key=None):
            headers = {'Content-Type': 'application/json'}
            if key:
                headers['Idempotency-Key'] = key
            request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}' + path, data=json.dumps(payload).encode(), headers=headers, method=method)
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        try:
            with tempfile.TemporaryDirectory() as directory:
                state_path = Path(directory) / 'state.json'
                prepared = benchmark.prepare(fixture())
                with self.assertRaises(OSError):
                    benchmark.submit(client, prepared, state_path)
                saved = json.loads(state_path.read_text())
                self.assertIsNone(saved['run_id'])
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    states = list(pool.map(lambda _: benchmark.submit(client, prepared, state_path), range(2)))
                self.assertEqual(len(records), 1)
                self.assertEqual(len(creates), 2, 'only response recovery resubmits; known identities use GET/title only')
                self.assertEqual(creates[0], creates[1])
                self.assertEqual(states[0]['run_id'], states[1]['run_id'])
                self.assertEqual(states[0]['idempotency_key'], saved['idempotency_key'])
                self.assertEqual(os.stat(state_path).st_mode & 0o777, 0o600)
                changed = {**prepared, 'request_sha256': 'different'}
                with self.assertRaises(RuntimeError):
                    benchmark.submit(client, changed, state_path)
                self.assertEqual(len(creates), 2)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_snapshot_is_get_only_and_metrics_do_not_claim_truth(self):
        calls = []
        def client(method, path, *_):
            calls.append((method, path))
            if path == '/runs/run':
                return 200, {'state': {'status': 'running'}}
            if path.endswith('/progress'):
                return 200, {'phase': 'research'}
            if path.endswith('/artifacts'):
                return 200, [{'id': 'draft'}]
            return 200, {'id': 'draft', 'kind': 'draft', 'content': {'markdown': 'Claim [one](https://official.example/a) [again](https://official.example/a)', 'partial': True, 'gaps': ['Unknown area']}}
        observed = benchmark.snapshot(client, 'run')
        self.assertTrue(all(method == 'GET' for method, _ in calls))
        shape = observed['artifact_shape'][0]
        self.assertTrue(shape['structural_only'])
        self.assertTrue(shape['partial'])
        self.assertEqual(shape['url_mentions'], 2)
        self.assertEqual(shape['unique_urls'], 1)
        self.assertIn('not independent factual verification', observed['quality_caveat'])

    def test_quote_checks_distinguish_provenance_from_validity(self):
        value = {'passages':[{'operation_id':'op','passage_id':'p','passage':{'source_url':'https://example.org','untrusted_source_text':'Exact copied passage'}}],
                 'checkpoints':[{'operation_id':'op','content':{'claims':[{'supports':[{'passage_id':'p','quote':'Exact copied'},{'passage_id':'p','quote':'invented quote'},{'passage_id':'missing','quote':'text'}]}]}}], 'snapshots':[]}
        result = benchmark.evaluate_evidence(value)
        self.assertEqual(result['quote_links_checked'], 3)
        self.assertEqual(result['missing_passage_links'], 1)
        self.assertEqual(result['quote_substring_failures'], 1)
        self.assertTrue(result['provenance_only'])
        self.assertEqual(result['claim_truth_or_entailment'], 'not independently evaluated')


if __name__ == '__main__':
    unittest.main()
