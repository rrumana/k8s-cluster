"""No cluster/model requests: private fixtures and loopback admission recovery."""
import concurrent.futures
import importlib.util
import hashlib
from unittest import mock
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
    def setUp(self):
        raw=fixture()['runs'][0]['state']['request']['brief'].encode()
        patch=mock.patch.multiple(benchmark,ORIGINAL_BRIEF_SHA256=hashlib.sha256(raw).hexdigest(),ORIGINAL_BRIEF_BYTES=len(raw))
        patch.start();self.addCleanup(patch.stop)

    def test_only_raw_question_is_supplied_and_history_is_excluded(self):
        prepared=benchmark.prepare(fixture())
        self.assertEqual(prepared['request']['brief'],fixture()['runs'][0]['state']['request']['brief'])
        for row in fixture()['runs'][0]['clarifications']:
            for text in row['questions']+[row['answer'] or 'Operator guidance']:
                self.assertNotIn(text,prepared['request']['brief'])
        self.assertNotIn('noninteractive',prepared['request'])
        self.assertEqual(prepared['request']['profile'],{'fanout':4,'budget_seconds':7200,'review_cycles':3})
        self.assertEqual(prepared['input_mode'],'unassisted_original')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'private.json';benchmark.private_write(path,prepared)
            self.assertEqual(os.stat(path).st_mode&0o777,0o600)

    def test_execute_guard_rejects_augmented_or_noninteractive_payload_before_io(self):
        prepared=benchmark.prepare(fixture());calls=[]
        def client(*args):calls.append(args);raise AssertionError('must not reach network')
        changes=[{'brief':prepared['request']['brief']+'\nQuestion/answer or operator guidance'}, {'brief':'System guidance\n'+prepared['request']['brief']},{'noninteractive':True},{'profile':{'fanout':4,'budget_seconds':600,'review_cycles':3}}]
        with tempfile.TemporaryDirectory() as directory:
            for changeset in changes:
                request={**prepared['request'],**changeset};changed={**prepared,'request':request,'request_sha256':benchmark.digest(request)}
                with self.assertRaises(RuntimeError):benchmark.submit(client,changed,Path(directory)/'state.json')
            self.assertFalse((Path(directory)/'state.json').exists())
        self.assertEqual(calls,[])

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
            if path.endswith('/clarifications'):
                return 200, []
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

    def test_prior_slice_quote_scope_rejects_other_packets_and_future_slices(self):
        operations = [{'operation_id':op,'run_id':'run','revision':1,'cycle':1,'packet_id':packet,'slice':index} for op,packet,index in [('prior','a',0),('current','a',1),('future','a',2),('other','b',0)]]
        passages = [{'operation_id':op,'passage_id':op,'passage':{'untrusted_source_text':'Exact quote'}} for op in ('prior','future','other')]
        value = {'packet_operations':operations,'passages':passages,'snapshots':[], 'checkpoints':[{'operation_id':'current','content':{'claims':[{'supports':[]}]}}]}
        # Quotes from another packet or a later slice are unavailable to this checkpoint.
        value['checkpoints'][0]['content']['claims'][0]['supports'] = [{'passage_id':op,'quote':quote} for op,quote in [('prior','Exact quote'),('future','Exact quote'),('other','Exact quote'),('prior','invented')]]
        result = benchmark.evaluate_evidence(value)
        self.assertEqual(result['prior_slice_quote_links'], 1)
        self.assertEqual(result['missing_passage_links'], 2)
        self.assertEqual(result['quote_substring_failures'], 1)

    def test_independent_cost_arithmetic_preserves_unknowns_and_separate_bases(self):
        rows = [{'id':'base','component':'base','scenario':'baseline','basis':'gross','unit':'unit','low_cents':101,'high_cents':203,'quantity':3,'claim_ids':['claim']},
                {'id':'unknown','component':'unknown','scenario':'upgrade','basis':'incremental','unit':'unit','low_cents':50,'high_cents':80,'quantity':None,'claim_ids':['claim']}]
        calculation = {'currency':'USD','estimates':[{**rows[0],'total_low_cents':303,'total_high_cents':609},{**rows[1],'total_low_cents':None,'total_high_cents':None}],
                       'subtotals':[{'scenario':'baseline','basis':'gross','known_quantity_subtotal_low_cents':303,'known_quantity_subtotal_high_cents':609,'all_quantities_known':True},{'scenario':'upgrade','basis':'incremental','known_quantity_subtotal_low_cents':0,'known_quantity_subtotal_high_cents':0,'all_quantities_known':False}]}
        checkpoint = {'id':'checkpoint','content':{'claims':[{'id':'claim'}],'estimates':rows,'cost_calculation':calculation}}
        result = benchmark.evaluate_arithmetic([checkpoint])
        self.assertEqual(result['rows_checked'],2)
        self.assertEqual(result['unknown_quantity_rows'],1)
        self.assertEqual(result['issues'],[])
        calculation['estimates'][1]['total_low_cents'] = 0
        calculation['subtotals'][0]['known_quantity_subtotal_high_cents'] = 610
        result = benchmark.evaluate_arithmetic([checkpoint])
        self.assertEqual({issue['kind'] for issue in result['issues']},{'row_arithmetic_or_basis_mismatch','subtotal_arithmetic_mismatch'})

    def test_publication_binding_and_quality_rubric_do_not_invent_validation(self):
        prepared = benchmark.prepare(fixture())
        observed = {'run':{'id':'run','state':{'request':prepared['request'],'revision':1,'artifact_id':'report','approved_digest':'approved'}},
                    'artifacts':[{'id':'report','kind':'report','revision':1,'digest':'approved','content':{'snapshot_id':'snapshot','snapshot_digest':'snapshot-digest'}}]}
        evidence = {'passages':[],'checkpoints':[],'snapshots':[{'id':'snapshot','run_id':'run','revision':1,'digest':'snapshot-digest'}],
                    'seals':[{'snapshot_id':'snapshot','run_id':'run','revision':1}], 'reviews':[{'approved':True,'draft_digest':'approved'}]}
        result = benchmark.quality_review(prepared,observed,evidence)
        self.assertTrue(result['request_identity_matches'])
        self.assertTrue(result['publication_identity_bound'])
        self.assertEqual(result['verdict'],'NOT_ASSESSED')
        self.assertTrue(all(row['status']=='not_evaluated' for row in result['manual_review']))
        evidence['seals'][0]['revision'] = 2
        self.assertFalse(benchmark.quality_review(prepared,observed,evidence)['publication_identity_bound'])

    def test_read_only_observation_uses_immutable_saved_input(self):
        prepared = benchmark.prepare(fixture(),budget=7200)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'request-private.json'
            benchmark.private_write(path,prepared)
            self.assertEqual(benchmark.load_prepared(path),prepared)
            self.assertEqual(benchmark.load_prepared(path,budget=7200),prepared)
            with self.assertRaises(RuntimeError):
                benchmark.load_prepared(path,budget=600)
            altered = json.loads(path.read_text())
            altered['request']['brief'] = 'Altered after admission'
            benchmark.private_write(path,altered)
            with self.assertRaises(RuntimeError):
                benchmark.load_prepared(path)

    def test_passage_offsets_use_characters_not_bytes_and_do_not_claim_full_hash(self):
        passage={'source_url':'https://example.org','untrusted_source_text':'éa','start':2,'end':4,'total_chars':10,'content_sha256':'a'*64}
        value={'passages':[{'operation_id':'op','passage_id':'p','passage':passage}],'checkpoints':[],'snapshots':[], 'tool_outcomes':[{'tool':'search_web','outcome':'empty'},{'tool':'read_document','outcome':'error'}]}
        result=benchmark.evaluate_evidence(value)
        self.assertEqual(result['passage_offset_failures'],0)
        self.assertEqual(result['document_hash_format_failures'],0)
        self.assertIn('cannot independently reproduce',result['document_hash_qualification'])
        self.assertEqual(result['recorded_tool_outcomes'],{'read_document:error':1,'search_web:empty':1})
        passage['end']=5
        self.assertEqual(benchmark.evaluate_evidence(value)['passage_offset_failures'],1)

    def test_reported_usage_and_coverage_are_not_reserved_tokens_or_truth(self):
        value={'packet_operations':[{'operation_id':'op','run_id':'r','revision':1,'cycle':1,'packet_id':'a'}],
               'budgets':[{'run_id':'r','revision':1,'cycle':1,'packet_id':'a','searches_used':2,'turns_used':3,'tokens_reserved':4000}],
               'tool_outcomes':[{'operation_id':'op','tool':'open_document','outcome':'error'}],
               'reviews':[{'created_at':'1','approved':True,'coverage':[{'requirement_id':'cost','status':'unanswered','evidence_claim_ids':[],'explanation':'Saved quote is not a total'}]}],
               'phase_receipts':[{'request':{'phase':'review','cycle':1,'adaptive_research':True},'response':{'approved':True,'review_action':'accept'}}]}
        progress={'stop_reason':'no_actionable_work','evidence':{'coverage':{'requirements':[{'id':'cost','priority':'core'}]}}}
        result=benchmark.usage_and_routing(value,progress)
        self.assertIsNone(result['provider_reported_tokens'])
        self.assertEqual(result['review_assessed_core_answered'],0)
        self.assertEqual(result['per_packet'][0]['tool_outcomes'],{'open_document:error':1})
        value['turn_usage']=[{'operation_id':'op','prompt_tokens':100,'output_tokens':20,'total_tokens':120}]
        result=benchmark.usage_and_routing(value,progress)
        self.assertEqual(result['provider_reported_tokens']['total_tokens'],120)
        self.assertEqual(result['budget_charge_tokens'],4000)
        self.assertEqual(result['routing'][0]['review_action'],'accept')
        self.assertEqual(result['workflow_stop_reason'],'no_actionable_work')
        value['reviews'][0]['coverage']=None
        self.assertIsNone(benchmark.usage_and_routing(value,progress)['review_assessed_core_answered'])

    def test_only_real_live_clarification_answers_qualify_later_context(self):
        prepared=benchmark.prepare(fixture());raw=prepared['request']['brief']
        observed={'run':{'state':{'request':prepared['request'],'instructions':[raw,'Actual live answer'] }},'clarifications':[{'revision':1,'questions':['Live question?'],'answer':'Actual live answer','answered_at':'now'}]}
        self.assertEqual(benchmark.input_qualification(observed)['classification'],'unassisted_original_with_live_clarifications')
        observed['clarifications']=[]
        self.assertEqual(benchmark.input_qualification(observed)['classification'],'assisted_diagnostic')
        observed['run']['state']['instructions']=[raw]
        observed['run']['state']['request']={**prepared['request'],'brief':raw+' appended prior answers'}
        self.assertEqual(benchmark.input_qualification(observed)['classification'],'assisted_diagnostic')

    def test_adaptive_package_units_and_unselected_alternatives(self):
        row={'id':'selected','component':'package','scenario':'upgrade','basis':'gross','unit':'system','unit_type':'package','quantity_unit':'system','include_in_total':True,'low_cents':10000,'high_cents':20000,'quantity':1,'claim_ids':['claim']}
        alternate={**row,'id':'alternative','include_in_total':False,'low_cents':30000,'high_cents':40000}
        calculated={'schema_version':2,'currency':'USD','estimates':[{**row,'total_low_cents':10000,'total_high_cents':20000},{**alternate,'total_low_cents':30000,'total_high_cents':40000}],
                    'subtotals':[{'scenario':'upgrade','basis':'gross','known_quantity_subtotal_low_cents':10000,'known_quantity_subtotal_high_cents':20000,'all_quantities_known':True}]}
        checkpoint={'id':'checkpoint','content':{'claims':[{'id':'claim'}],'estimates':[row,alternate],'cost_calculation':calculated}}
        self.assertEqual(benchmark.evaluate_arithmetic([checkpoint])['issues'],[])
        row['quantity']=10
        self.assertIn('invalid_package_quantity',{issue['kind'] for issue in benchmark.evaluate_arithmetic([checkpoint])['issues']})
        row['quantity']=1;row['quantity_unit']='capacity'
        self.assertIn('quantity_unit_mismatch',{issue['kind'] for issue in benchmark.evaluate_arithmetic([checkpoint])['issues']})


if __name__ == '__main__':
    unittest.main()
