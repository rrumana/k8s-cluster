#!/usr/bin/env python3
"""Prepare an exact private housing fixture; execution requires explicit --execute.

No prompt or artifact content is printed. Fixtures/results remain in a mode-0700
cache directory, with mode-0600 files. --snapshot performs GETs only. Numerical
report statistics describe output shape, not factual or construction quality.
"""
import argparse
from collections import Counter
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
import uuid

ORIGINAL = '26f144d9-d952-4b8c-854d-c28719b88efd'
API = '/api/agent-platform/v1'
ORIGINAL_BRIEF_SHA256 = '2b06e12e125974c43a4ddccd00d292a225938cd5fc93ab9fa8cc16039332ce78'
ORIGINAL_BRIEF_BYTES = 2429
DEFAULT_CACHE = Path.home() / '.cache/agent-platform/original-housing-v2-20261115'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def private_write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as target:
            json.dump(value, target, ensure_ascii=False, indent=2)
            target.write('\n')
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_prepared(path, budget=None):
    value = json.loads(Path(path).read_text())
    if value['request_sha256'] != digest(value['request']):
        raise RuntimeError('saved benchmark request hash mismatch')
    if budget is not None and budget != value['request']['profile']['budget_seconds']:
        raise RuntimeError('budget differs from the saved immutable benchmark request')
    return value


def validate_unassisted_request(request):
    if set(request) != {'kind','brief','profile','incremental'} or request['kind'] != 'research' or request['incremental'] is not True:
        raise RuntimeError('benchmark admission requires the original interactive research request only')
    if request['profile'] != {'fanout':4,'budget_seconds':7200,'review_cycles':3}:
        raise RuntimeError('benchmark requires the full 7200-second, four-investigator profile')
    raw = request['brief'].encode('utf-8')
    if len(raw) != ORIGINAL_BRIEF_BYTES or hashlib.sha256(raw).hexdigest() != ORIGINAL_BRIEF_SHA256:
        raise RuntimeError('original question byte/hash guard failed; appended context or instructions are prohibited')


def prepare(baseline, budget=7200):
    original = next(run for run in baseline['runs'] if run['id'] == ORIGINAL)
    # Prior clarifications remain diagnostic records, never prefilled user input.
    brief = original['state']['request']['brief']
    request = {'kind':'research','brief':brief,'profile':{'fanout':4,'budget_seconds':budget,'review_cycles':3},'incremental':True}
    validate_unassisted_request(request)
    return {'schema_version':2,'input_mode':'unassisted_original','request':request,'title':'Housing estimate · unassisted benchmark 1',
            'source_run_ids':[ORIGINAL],'original_brief_sha256':ORIGINAL_BRIEF_SHA256,
            'answered_clarification_ids':[],'unanswered_clarification_ids':[],'historical_clarifications_excluded':True,
            'request_sha256':digest(request)}


def submit(client, prepared, state_path):
    validate_unassisted_request(prepared['request'])
    if prepared['request_sha256'] != digest(prepared['request']):
        raise RuntimeError('benchmark request identity was changed')
    state_path = Path(state_path)
    with os.fdopen(os.open(str(state_path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _submit(client, prepared, state_path)


def _submit(client, prepared, state_path):
    state_path = Path(state_path)
    if state_path.exists():
        state = json.loads(state_path.read_text())
        if state['request_sha256'] != prepared['request_sha256']:
            raise RuntimeError('saved request differs from submission identity; refusing a duplicate benchmark')
    else:
        state = {'schema_version': 1, 'request_sha256': prepared['request_sha256'], 'idempotency_key': 'housing-benchmark-' + str(uuid.uuid4()), 'run_id': None, 'submission_started_at': time.time()}
        private_write(state_path, state)
    if not state['run_id']:
        # If the response is lost, caller may rerun with this exact durable key.
        # A transport error never causes an automatic second submission here.
        status, record = client('POST', '/runs', prepared['request'], state['idempotency_key'])
        if status not in (200, 201):
            raise RuntimeError(f'benchmark admission returned HTTP {status}')
        state['run_id'] = str(uuid.UUID(record['id']))
        private_write(state_path, state)
    status, _ = client('POST', '/runs/' + state['run_id'] + '/title', {'title': prepared['title']})
    if status != 200:
        raise RuntimeError(f'benchmark title returned HTTP {status}; saved run identity retained')
    return state


def artifact_shape(artifact):
    content = artifact.get('content', {})
    markdown = content.get('markdown', '')
    urls = re.findall(r'https?://[^\s<>\]\)"\']+', markdown)
    return {'id': artifact['id'], 'kind': artifact['kind'], 'digest': artifact.get('digest'), 'test_only': artifact.get('test_only'), 'partial': content.get('partial', False), 'gaps': len(content.get('gaps', [])), 'markdown_bytes': len(markdown.encode()), 'word_count': len(markdown.split()), 'url_mentions': len(urls), 'unique_urls': len(set(urls)), 'structural_only': True, 'created_at':artifact.get('created_at')}


def snapshot(client, run_id):
    status, run = client('GET', '/runs/' + run_id)
    if status != 200:
        raise RuntimeError(f'benchmark status returned HTTP {status}')
    status, progress = client('GET', '/runs/' + run_id + '/progress')
    if status != 200:
        raise RuntimeError(f'benchmark progress returned HTTP {status}')
    status, summaries = client('GET', '/runs/' + run_id + '/artifacts')
    if status != 200:
        raise RuntimeError(f'benchmark artifacts returned HTTP {status}')
    artifacts = []
    for summary in summaries:
        status, artifact = client('GET', '/artifacts/' + summary['id'])
        if status != 200:
            raise RuntimeError(f'benchmark artifact returned HTTP {status}')
        artifact['created_at'] = summary.get('created_at')
        artifacts.append(artifact)
    status, clarifications = client('GET', '/runs/' + run_id + '/clarifications')
    if status != 200 or not isinstance(clarifications,list):
        raise RuntimeError(f'benchmark clarification history returned HTTP {status}')
    return {'schema_version': 2, 'captured_at': time.time(), 'clarifications':clarifications, 'run': run, 'progress': progress, 'artifacts': artifacts, 'artifact_shape': [artifact_shape(artifact) for artifact in artifacts], 'quality_caveat': 'Counts and reported coverage are not independent factual verification. Compare evidence support, assumptions and conditional costs manually.'}


def evaluate_evidence(value):
    operations = {row['operation_id']:row for row in value.get('packet_operations', [])}
    passages = value['passages']
    by_id = {}
    for row in passages:
        by_id.setdefault(row['passage_id'], []).append(row)
    links = missing = invalid_quotes = claims = prior_slice_links = 0
    offset_failures = metadata_unavailable = hash_format_failures = 0
    for row in passages:
        passage = row['passage']
        if not all(key in passage for key in ('start','end','total_chars','content_sha256')):
            metadata_unavailable += 1
            continue
        start,end,total = (passage[key] for key in ('start','end','total_chars'))
        if not all(type(n) is int for n in (start,end,total)) or not 0 <= start <= end <= total or end-start != len(passage.get('untrusted_source_text','')):
            offset_failures += 1
        if not re.fullmatch(r'[0-9a-fA-F]{64}',str(passage['content_sha256'])):
            hash_format_failures += 1
    for checkpoint in value['checkpoints']:
        current = operations.get(checkpoint['operation_id'])
        for claim in checkpoint['content'].get('claims', []):
            claims += 1
            for support in claim.get('supports', []):
                links += 1
                candidates = []
                for row in by_id.get(support['passage_id'], []):
                    source = operations.get(row['operation_id'])
                    same_operation = row['operation_id'] == checkpoint['operation_id']
                    prior_in_packet = current and source and all(source[key] == current[key] for key in ('run_id','revision','cycle','packet_id')) and source['slice'] <= current['slice']
                    if same_operation or prior_in_packet:
                        candidates.append(row)
                matches = [row for row in candidates if support.get('quote') and support['quote'] in row['passage'].get('untrusted_source_text', '')]
                if not candidates:
                    missing += 1
                elif not matches:
                    invalid_quotes += 1
                elif all(row['operation_id'] != checkpoint['operation_id'] for row in matches):
                    prior_slice_links += 1
    return {'copied_passage_records':len(passages), 'distinct_source_urls':len({row['passage'].get('source_url') for row in passages if row['passage'].get('source_url')}),
            'checkpoints':len(value['checkpoints']), 'claims':claims,'quote_links_checked':links,'missing_passage_links':missing,'quote_substring_failures':invalid_quotes,'prior_slice_quote_links':prior_slice_links,
            'snapshots':len(value['snapshots']),'passage_offset_failures':offset_failures,'passage_metadata_unavailable':metadata_unavailable,'document_hash_format_failures':hash_format_failures,'document_hash_qualification':'Upstream full-document digest retained; excerpt bytes alone cannot independently reproduce it.','recorded_tool_outcomes':dict(sorted(Counter(row['tool']+':'+row['outcome'] for row in value.get('tool_outcomes',[])).items())), 'provenance_only':True,'claim_truth_or_entailment':'not independently evaluated','coverage_adequacy':'requires human review'}


def evaluate_arithmetic(checkpoints):
    issues = []
    rows_checked = 0
    unknown_quantities = 0
    component_owners = {}
    for checkpoint in checkpoints:
        content = checkpoint['content']
        estimates = content.get('estimates', [])
        calculation = content.get('cost_calculation')
        if not estimates:
            continue
        identifier = checkpoint['id']
        if not isinstance(calculation, dict) or calculation.get('currency') != 'USD':
            issues.append({'checkpoint_id':identifier,'kind':'missing_or_non_usd_calculation'})
            continue
        outputs = {row['id']:row for row in calculation.get('estimates', [])}
        groups = {}
        owned = set()
        claim_ids = {claim.get('id') for claim in content.get('claims', [])}
        if len(outputs) != len(estimates) or set(outputs) != {row['id'] for row in estimates}:
            issues.append({'checkpoint_id':identifier,'kind':'estimate_identity_mismatch'})
        for row in estimates:
            rows_checked += 1
            key = (row.get('scenario'),row.get('basis'))
            ownership = (row.get('scenario'), ' '.join(row.get('component','').lower().split()))
            adaptive = calculation.get('schema_version',1)>=2
            selected = row.get('include_in_total') if adaptive else True
            if adaptive:
                normalize=lambda text:' '.join(text.lower().split())
                if row.get('unit_type') not in ('package','per_unit') or type(selected) is not bool:
                    issues.append({'checkpoint_id':identifier,'estimate_id':row['id'],'kind':'invalid_declared_unit_or_selection'})
                if normalize(row.get('quantity_unit','')) != normalize(row.get('unit','')):
                    issues.append({'checkpoint_id':identifier,'estimate_id':row['id'],'kind':'quantity_unit_mismatch'})
                if row.get('unit_type')=='package' and row.get('quantity') not in (None,1):
                    issues.append({'checkpoint_id':identifier,'estimate_id':row['id'],'kind':'invalid_package_quantity'})
            if selected:
                component_owners.setdefault(ownership,set()).add(identifier)
            if selected and ownership in owned:
                issues.append({'checkpoint_id':identifier,'kind':'duplicate_component_ownership'})
            if selected:owned.add(ownership)
            low, high, quantity = row.get('low_cents'),row.get('high_cents'),row.get('quantity')
            if key[0] not in ('baseline','upgrade') or key[1] not in ('gross','incremental') or not all(type(n) is int for n in (low, high)) or low < 0 or high < low or high > 100_000_000_000 or (quantity is not None and (type(quantity) is not int or not 1 <= quantity <= 1_000_000)):
                issues.append({'checkpoint_id':identifier,'kind':'invalid_numeric_basis_or_bounds'})
                continue
            if not row.get('claim_ids') or not set(row['claim_ids']) <= claim_ids:
                issues.append({'checkpoint_id':identifier,'kind':'missing_cost_claim_reference'})
            total_low = None if quantity is None else low * quantity
            total_high = None if quantity is None else high * quantity
            unknown_quantities += quantity is None
            actual = outputs.get(row['id'], {})
            fields=('component','scenario','basis','unit','low_cents','high_cents','quantity','claim_ids')+(('unit_type','quantity_unit','include_in_total') if adaptive else ())
            if any(actual.get(field) != row.get(field) for field in fields) or actual.get('total_low_cents') != total_low or actual.get('total_high_cents') != total_high:
                issues.append({'checkpoint_id':identifier,'estimate_id':row['id'],'kind':'row_arithmetic_or_basis_mismatch'})
            if selected:
                group=groups.setdefault(key,[0,0,True])
                if quantity is None:group[2]=False
                else:
                    group[0]+=total_low
                    group[1]+=total_high
        subtotals = {(row['scenario'],row['basis']):row for row in calculation.get('subtotals', [])}
        if set(subtotals) != set(groups):
            issues.append({'checkpoint_id':identifier,'kind':'subtotal_groups_mismatch'})
        for key,(low,high,known) in groups.items():
            actual = subtotals.get(key, {})
            if actual.get('known_quantity_subtotal_low_cents') != low or actual.get('known_quantity_subtotal_high_cents') != high or actual.get('all_quantities_known') is not known:
                issues.append({'checkpoint_id':identifier,'scenario':key[0],'basis':key[1],'kind':'subtotal_arithmetic_mismatch'})
    return {'rows_checked':rows_checked,'unknown_quantity_rows':unknown_quantities,'issues':issues,
            'cross_checkpoint_component_overlap_candidates':sum(len(owners)>1 for owners in component_owners.values()),
            'scope':'Exact arithmetic and declared references only. Source prices, units, comparability and cross-checkpoint ownership still require human review.'}


def usage_and_routing(value, progress=None):
    usage = value.get('turn_usage')
    reported = None
    if usage:
        reported = {field:sum(row[field] for row in usage) for field in ('prompt_tokens','output_tokens','total_tokens')}
    operations = {row['operation_id']:row for row in value.get('packet_operations',[])}
    packets = []
    for budget in value.get('budgets',[]):
        ids = {identifier for identifier,op in operations.items() if all(op[key] == budget[key] for key in ('run_id','revision','cycle','packet_id'))}
        settled = [row for row in usage or [] if row['operation_id'] in ids]
        outcomes = [row for row in value.get('tool_outcomes',[]) if row['operation_id'] in ids]
        packets.append({'packet_id':budget['packet_id'],'revision':budget['revision'],'cycle':budget['cycle'],
            'searches_used':budget['searches_used'],'turns_reserved':budget['turns_used'],'budget_charge_tokens':budget['tokens_reserved'],
            'provider_reported_total_tokens':sum(row['total_tokens'] for row in settled) if settled else None,'settled_turns':len(settled),
            'tool_outcomes':dict(sorted(Counter(row['tool']+':'+row['outcome'] for row in outcomes).items()))})
    reviews = sorted(value.get('reviews',[]),key=lambda row:row.get('created_at',''))
    coverage = reviews[-1].get('coverage') if reviews else None
    coverage = coverage if coverage else None
    requirements = ((progress or {}).get('evidence') or {}).get('coverage') or {}
    core = {row['id'] for row in requirements.get('requirements',[]) if row.get('priority') == 'core'}
    routes = []
    for phase in value.get('phase_receipts',[]):
        request,response = phase['request'],phase.get('response') or {}
        routes.append({'phase':request['phase'],'cycle':request.get('cycle'),'adaptive_research':request.get('adaptive_research',False),
            'review_action':response.get('review_action'),'approved':response.get('approved'),
            'research_packets':len(response.get('work_packets',[])),'edit_jobs':len(response.get('edit_tasks',[])),
            'coverage':response.get('coverage') or None,'slice_state':response.get('slice_state'),'stop_reason':response.get('stop_reason')})
    return {'settled_turns':len(usage or []),'provider_reported_tokens':reported,'provider_usage_qualification':'Runtime-forwarded provider metadata; not independent billing verification. Missing usage is unknown, not zero.',
            'budget_charge_tokens':sum(row['tokens_reserved'] for row in value.get('budgets',[])),
            'turns_reserved':sum(row['turns_used'] for row in value.get('budgets',[])),
            'per_packet':packets,'review_assessed_coverage':coverage,
            'review_assessed_core_answered':sum(row['status']=='answered' and row['requirement_id'] in core for row in coverage) if coverage is not None and core else None,
            'core_requirement_count':len(core) if core else None,'routing':routes,
            'workflow_stop_reason':(progress or {}).get('stop_reason')}


def input_qualification(observed):
    state = observed['run']['state']
    request = state['request']
    raw = request['brief'].encode('utf-8')
    instructions=state.get('instructions',[request['brief']])
    original_only = bool(instructions) and instructions[0]==request['brief'] and len(raw) == ORIGINAL_BRIEF_BYTES and hashlib.sha256(raw).hexdigest() == ORIGINAL_BRIEF_SHA256 and not request.get('noninteractive',False)
    questions = observed.get('clarifications')
    unexplained = []
    if len(instructions)>1:
        if questions is None:
            return {'classification':'assisted_diagnostic' if not original_only else 'unknown_later_context','raw_original_matches':original_only,'unprompted_instruction_indexes':None}
        unexplained = [index for index,text in enumerate(instructions) if index>0 and not any(q.get('questions') and q.get('answered_at') and q['revision']==index and q.get('answer')==text for q in questions)]
    return {'classification':'unassisted_original_with_live_clarifications' if original_only and not unexplained else 'assisted_diagnostic',
            'raw_original_matches':original_only,'unprompted_instruction_indexes':unexplained,
            'live_answered_rounds':sum(bool(q.get('answered_at')) for q in questions or [])}


def quality_review(prepared, observed, evidence):
    state = observed['run']['state']
    report = next((artifact for artifact in observed['artifacts'] if artifact['id'] == state.get('artifact_id') and artifact['kind'] == 'report'), None)
    bound = None
    if report:
        content = report['content']
        snapshot = next((row for row in evidence['snapshots'] if row['id'] == content.get('snapshot_id') and row['digest'] == content.get('snapshot_digest')), None)
        bound = bool(report.get('digest') == state.get('approved_digest') and snapshot
            and snapshot['run_id'] == observed['run']['id'] and snapshot['revision'] == report['revision'] == state['revision']
            and any(seal['snapshot_id'] == snapshot['id'] and seal['run_id'] == snapshot['run_id'] and seal['revision'] == snapshot['revision'] for seal in evidence.get('seals', []))
            and any(review['approved'] and review['draft_digest'] == report['digest'] for review in evidence.get('reviews', [])))
    rubric = [
        ('owner_scope','Compare the exact original question and only answers to clarification questions actually asked in this run. Historical answers and operator-supplied instructions are not an unassisted baseline.'),
        ('coverage','Map each answer-contract requirement to report sections and saved support. Missing evidence and inadequate answers are distinct; counts do not establish completeness.'),
        ('source_support','Inspect each central factual/numeric claim: quoted passage must actually support its meaning, unit, region and date; URL/hash/offset provenance alone is insufficient.'),
        ('arithmetic','Reconcile every reported total with supported quantities and same-basis cost rows. Preserve unknown quantities, separate gross/incremental costs and explain exclusions; endpoints are not statistical confidence intervals.'),
        ('contradictions','Resolve conflicting sources, incompatible dates/units and duplicated cost ownership across packets. Do not add overlapping baseline and upgrade allowances or average away incompatible scopes.'),
        ('uncertainty','Identify unavailable sources, unsupported assumptions and unresolved reviewer issues. A model-approved partial report must still disclose its actual gaps.'),
        ('delivery','Check first saved evidence/provisional report timing, publication identity and typed stop reason; confirmed cleanup may extend beyond the research deadline.'),
    ]
    return {'schema_version':2,'benchmark_input_qualification':input_qualification(observed),'request_identity_matches':state.get('request') == prepared['request'],
            'publication_identity_bound':bound,'provenance':evaluate_evidence(evidence),'arithmetic':evaluate_arithmetic(evidence['checkpoints']),'usage_and_routing':usage_and_routing(evidence,observed.get('progress')),
            'manual_review':[{'dimension':name,'status':'not_evaluated','check':check,'notes':[]} for name,check in rubric],
            'verdict':'NOT_ASSESSED','qualification':'No automatic factual-quality or cost-accuracy score. Complete the evidence-based manual review before judging the housing estimate.'}


def capture_evidence(run_id):
    run_id = str(uuid.UUID(run_id))
    # Root/operator-only evaluation helper. Every row is fenced to the owner and
    # saved benchmark UUID. No prompt, thought, credential or source text is logged.
    sql = f"""SELECT jsonb_build_object(
      'run_id',r.id,'run_state',r.state,'run_created_at',r.created_at,'research_started_at',(SELECT min(created_at) FROM run_events WHERE run_id=r.id AND kind='research_started'),
      'phase_receipts',(SELECT coalesce(jsonb_agg(jsonb_build_object('idempotency_key',p.idempotency_key,'request',p.request-'brief','response',p.response,'created_at',p.created_at) ORDER BY p.created_at,p.idempotency_key),'[]'::jsonb) FROM research_phase_receipts p WHERE p.run_id=r.id),
      'operations',(SELECT coalesce(jsonb_agg(jsonb_build_object('id',o.id,'status',o.status,'agent_name',o.agent_name,'instruction_revision',o.instruction_revision,'created_at',o.created_at,'started_at',o.started_at,'updated_at',o.updated_at)),'[]'::jsonb) FROM agent_operations o WHERE o.run_id=r.id),
      'reviews',(SELECT coalesce(jsonb_agg(to_jsonb(v)),'[]'::jsonb) FROM research_reviews v JOIN research_artifacts a ON a.id=v.draft_id WHERE a.run_id=r.id),
      'tool_outcomes',(SELECT coalesce(jsonb_agg(to_jsonb(t)),'[]'::jsonb) FROM research_tool_outcomes t JOIN research_packet_operations o ON o.operation_id=t.operation_id WHERE o.run_id=r.id),
      'packet_operations',(SELECT coalesce(jsonb_agg(to_jsonb(o)),'[]'::jsonb) FROM research_packet_operations o WHERE o.run_id=r.id),
      'passages',(SELECT coalesce(jsonb_agg(to_jsonb(p)),'[]'::jsonb) FROM research_passages p JOIN research_packet_operations o ON o.operation_id=p.operation_id WHERE o.run_id=r.id),
      'checkpoints',(SELECT coalesce(jsonb_agg(to_jsonb(c)),'[]'::jsonb) FROM research_checkpoints c JOIN research_packet_operations o ON o.operation_id=c.operation_id WHERE o.run_id=r.id),
      'snapshots',(SELECT coalesce(jsonb_agg(to_jsonb(s)),'[]'::jsonb) FROM research_snapshots s WHERE s.run_id=r.id),
      'seals',(SELECT coalesce(jsonb_agg(to_jsonb(s)),'[]'::jsonb) FROM research_snapshot_seals s WHERE s.run_id=r.id),
      'budgets',(SELECT coalesce(jsonb_agg(to_jsonb(b)),'[]'::jsonb) FROM research_packet_budgets b WHERE b.run_id=r.id))
      FROM runs r WHERE r.id='{run_id}' AND r.owner='c582b58e-fc7d-446e-9a18-7c75d97c8801';"""
    probe = subprocess.run(['kubectl','-n','databases','exec','pg-ai-4','-c','postgres','--','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','agent_platform','-c',"SELECT to_regclass('research_turn_usage') IS NOT NULL"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=15)
    if probe.stdout.strip() == b't':
        sql = sql.replace("'run_id',r.id", "'turn_usage',(SELECT coalesce(jsonb_agg(to_jsonb(u)),'[]'::jsonb) FROM research_turn_usage u JOIN research_packet_operations o ON o.operation_id=u.operation_id WHERE o.run_id=r.id),'run_id',r.id",1)
    result = subprocess.run(['kubectl','-n','databases','exec','pg-ai-4','-c','postgres','--','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','agent_platform','-c',sql], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=45)
    value = json.loads(result.stdout)
    value['evaluation'] = evaluate_evidence(value)
    value['usage_and_routing'] = usage_and_routing(value)
    return value


class LiveClient:
    def __enter__(self):
        spec = importlib.util.spec_from_file_location('preview_smoke', Path(__file__).with_name('preview-smoke.py'))
        smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smoke)
        self.smoke = smoke
        self.token = smoke.secret('agent-platform', 'agent-platform-api', 'BRIDGE_TOKEN')
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        self.process = subprocess.Popen(['kubectl', '-n', 'agent-platform', 'port-forward', '--address', '127.0.0.1', 'service/agent-platform-api', f'{port}:8080'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.base = f'http://127.0.0.1:{port}'
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), smoke.NoRedirect())
        deadline = time.monotonic() + 20
        try:
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError('benchmark API port-forward exited')
                try:
                    if smoke.request(self.opener, self.base, 'GET', '/readyz')[0] in (200, 204):
                        return self
                except RuntimeError:
                    pass
                time.sleep(.2)
            raise RuntimeError('benchmark API port-forward did not become ready')
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __call__(self, method, path, payload=None, key=None):
        return self.smoke.request(self.opener, self.base, method, API + path, self.token, self.smoke.OWNER, payload, key)

    def __exit__(self, *_):
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
        self.token = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=DEFAULT_CACHE)
    parser.add_argument('--budget', type=int, help='Must be7200 seconds; no shortened benchmark substitute')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--execute', action='store_true', help='Create exactly one owner-visible benchmark after explicit rollout GO')
    action.add_argument('--evaluate', action='store_true', help='Offline provenance/arithmetic checks and explicit manual rubric from saved private snapshots')
    action.add_argument('--capture-evidence', action='store_true', help='Read-only private PostgreSQL provenance capture for the saved benchmark UUID')
    action.add_argument('--snapshot', action='store_true', help='GET-only snapshot of the saved benchmark identity')
    parser.add_argument('--wait', type=int, default=0, help='Observe saved run for at most this many seconds; no automatic cancellation')
    args = parser.parse_args()
    if (args.budget is not None and args.budget != 7200) or not 0 <= args.wait <= 10800:
        parser.error('benchmark budget must be7200; wait must be0..10800')
    args.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(args.cache, 0o700)
    if args.snapshot or args.capture_evidence or args.evaluate:
        # Read-only observation always uses the admitted immutable input, even if
        # an operator later refreshes the source baseline or changes CLI defaults.
        prepared = load_prepared(args.cache / 'request-private.json', args.budget)
    else:
        baseline = json.loads((args.cache / 'baseline-private.json').read_text())
        prepared = prepare(baseline, args.budget or 7200)
        prepared_path = args.cache / 'request-private.json'
        if prepared_path.exists() and json.loads(prepared_path.read_text()) != prepared:
            if (args.cache / 'submission-private.json').exists():
                raise RuntimeError('prepared input changed after submission identity was saved')
        private_write(prepared_path, prepared)
        comparison = {'schema_version': 1, 'legacy_runs': [{'id': run['id'], 'status': run['state']['status'], 'profile': run['state']['request']['profile'], 'artifact_shape': [artifact_shape(artifact) for artifact in run['artifacts']], 'evidence_metrics': 'not captured by legacy protocol'} for run in baseline['runs']], 'qualification':'Historical assisted diagnostics are not unassisted benchmark baselines.', 'evaluation_dimensions': ['Raw original question only; answers are accepted only after live clarification questions', 'Baseline and upgrades share one nonduplicated scope', 'Dollars per unit and conditional comparisons when totals are not justified', 'Claims link to copied source passages and exact quote/hash support', 'Coverage, source availability and claim validity remain separate', 'Provisional report available before final deadline', 'Typed stop reason and durable evidence surviving timeout/restart'], 'quality_caveat': 'Rubric requires independent human review; no automatic quality score or unsupported truth claim.'}
        private_write(args.cache / 'comparison-private.json', comparison)
    if args.evaluate:
        review = quality_review(prepared, json.loads((args.cache / 'latest-snapshot-private.json').read_text()), json.loads((args.cache / 'evidence-private.json').read_text()))
        private_write(args.cache / 'evaluation-private.json', review)
        print(json.dumps({'verdict':review['verdict'],'request_identity_matches':review['request_identity_matches'],'publication_identity_bound':review['publication_identity_bound'],'quote_link_failures':review['provenance']['missing_passage_links'] + review['provenance']['quote_substring_failures'],'arithmetic_issues':len(review['arithmetic']['issues']),'manual_dimensions_pending':len(review['manual_review'])}))
        return
    if args.capture_evidence:
        state = json.loads((args.cache / 'submission-private.json').read_text())
        if not state.get('run_id'):
            raise RuntimeError('saved benchmark identity is not confirmed; refusing evidence capture')
        evidence = capture_evidence(state['run_id'])
        private_write(args.cache / 'evidence-private.json', evidence)
        print(json.dumps({'run_id':state['run_id'], 'evaluation':evidence['evaluation']}))
        return
    if not (args.execute or args.snapshot):
        print(json.dumps({'result': 'PREPARED_ONLY', 'request_sha256': prepared['request_sha256'], 'answered_rounds': len(prepared['answered_clarification_ids']), 'explicit_unknown_rounds': len(prepared['unanswered_clarification_ids']), 'fanout':4,'original_question_bytes':ORIGINAL_BRIEF_BYTES,'original_question_sha256':ORIGINAL_BRIEF_SHA256,'live_requests_sent':0}))
        return
    with LiveClient() as client:
        if args.execute:
            state = submit(client, prepared, args.cache / 'submission-private.json')
        else:
            state = json.loads((args.cache / 'submission-private.json').read_text())
            if not state['run_id']:
                raise RuntimeError('saved admission outcome is unknown; snapshot cannot create a run')
        deadline = time.monotonic() + args.wait
        while True:
            observed = snapshot(client, state['run_id'])
            timing_path = args.cache / 'observation-times-private.json'
            timings = json.loads(timing_path.read_text()) if timing_path.exists() else {}
            now = observed['captured_at']
            if ((observed['progress'].get('evidence') or {}).get('counts') or {}).get('checkpoints', 0) > 0:
                timings.setdefault('evidence_first_observed_at', now)
            if any(artifact.get('provisional') is True for artifact in observed['artifacts']):
                timings.setdefault('provisional_first_observed_at', now)
            if any(artifact['kind'] == 'report' for artifact in observed['artifacts']):
                timings.setdefault('report_first_observed_at', now)
            timings['poll_seconds'] = 15
            timings['caveat'] = 'First observed times are polling bounds, not exact creation or factual-quality measures.'
            private_write(timing_path, timings)
            private_write(args.cache / 'latest-snapshot-private.json', observed)
            private_write(args.cache / f"snapshot-{time.time_ns()}-private.json", observed)
            print(json.dumps({'run_id': state['run_id'], 'status': observed['run']['state']['status'], 'phase':observed['progress'].get('phase'),'awaiting_input':observed['progress'].get('awaiting_input',False),'artifacts': len(observed['artifacts']), 'snapshot_saved': True}), flush=True)
            if observed['run']['state']['status'] in ('completed', 'failed', 'cancelled') or time.monotonic() >= deadline:
                return
            time.sleep(min(15, max(0, deadline - time.monotonic())))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as error:
        # Keep private prompt, response and credentials out of error output.
        raise SystemExit('Housing benchmark failed; inspect private fixture/state and HTTP status locally. ' + (str(error) if isinstance(error, RuntimeError) else type(error).__name__))
