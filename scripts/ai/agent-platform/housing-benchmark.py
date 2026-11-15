#!/usr/bin/env python3
"""Prepare an exact private housing fixture; execution requires explicit --execute.

No prompt or artifact content is printed. Fixtures/results remain in a mode-0700
cache directory, with mode-0600 files. --snapshot performs GETs only. Numerical
report statistics describe output shape, not factual or construction quality.
"""
import argparse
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
DEFAULT_CACHE = Path.home() / '.cache/agent-platform/housing-benchmark-20261115'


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


def prepare(baseline, budget=7200):
    runs = baseline['runs']
    original = next(run for run in runs if run['id'] == ORIGINAL)
    qa = sorted(({'source_run_id': run['id'], **row} for run in runs for row in run['clarifications']), key=lambda row: (row['created_at'], row['id']))
    answered = [row for row in qa if row['answered_at'] is not None]
    unanswered = [row for row in qa if row['answered_at'] is None]
    if len(answered) < 3:
        raise RuntimeError('private fixture is missing the three actual owner-answer rounds')
    brief = original['state']['request']['brief']
    parts = [brief, '\n\nRecorded owner clarification questions and exact answers (chronological):']
    for index, row in enumerate(answered, 1):
        parts.extend([f'\nClarification round {index}:', *[f'{n}. {question}' for n, question in enumerate(row['questions'], 1)], 'Owner answer (verbatim):', row['answer']])
    if unanswered:
        parts.append('\nQuestions that were not answered; preserve these as unknown variables:')
        for row in unanswered:
            parts.extend(row['questions'])
        parts.append('These questions have no recorded owner answers. Do not invent answers or numeric ranges. Research unit costs and conditional comparisons while keeping basement area and bathroom count explicitly unknown; do not stop all useful work solely for those unknowns.')
    request = {'kind': 'research', 'brief': '\n'.join(parts), 'profile': {'fanout': 4, 'budget_seconds': budget, 'review_cycles': 3}, 'incremental': True}
    return {'schema_version': 1, 'request': request, 'title': 'Housing estimate · incremental benchmark', 'source_run_ids': [run['id'] for run in runs], 'original_brief_sha256': hashlib.sha256(brief.encode()).hexdigest(), 'answered_clarification_ids': [row['id'] for row in answered], 'unanswered_clarification_ids': [row['id'] for row in unanswered], 'pending_policy': 'Explicitly unknown; unit costs and conditional comparisons, no invented owner answers', 'request_sha256': digest(request)}


def submit(client, prepared, state_path):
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
    return {'schema_version': 1, 'captured_at': time.time(), 'run': run, 'progress': progress, 'artifacts': artifacts, 'artifact_shape': [artifact_shape(artifact) for artifact in artifacts], 'quality_caveat': 'Counts and reported coverage are not independent factual verification. Compare evidence support, assumptions and conditional costs manually.'}


def evaluate_evidence(value):
    passages = {(row['operation_id'], row['passage_id']):row['passage'] for row in value['passages']}
    links = 0
    missing = 0
    invalid_quotes = 0
    claims = 0
    for checkpoint in value['checkpoints']:
        for claim in checkpoint['content'].get('claims', []):
            claims += 1
            for support in claim.get('supports', []):
                links += 1
                passage = passages.get((checkpoint['operation_id'], support['passage_id']))
                if passage is None:
                    missing += 1
                elif not support.get('quote') or support['quote'] not in passage.get('untrusted_source_text', ''):
                    invalid_quotes += 1
    return {'copied_passage_records':len(passages), 'distinct_source_urls':len({row.get('source_url') for row in passages.values() if row.get('source_url')}),
            'checkpoints':len(value['checkpoints']), 'claims':claims,'quote_links_checked':links,'missing_passage_links':missing,'quote_substring_failures':invalid_quotes,
            'snapshots':len(value['snapshots']), 'provenance_only':True,'claim_truth_or_entailment':'not independently evaluated','coverage_adequacy':'requires human review'}


def capture_evidence(run_id):
    run_id = str(uuid.UUID(run_id))
    # Root/operator-only evaluation helper. Every row is fenced to the owner and
    # saved benchmark UUID. No prompt, thought, credential or source text is logged.
    sql = f"""SELECT jsonb_build_object(
      'run_id',r.id,'run_state',r.state,'run_created_at',r.created_at,'research_started_at',(SELECT min(created_at) FROM run_events WHERE run_id=r.id AND kind='research_started'),
      'operations',(SELECT coalesce(jsonb_agg(jsonb_build_object('id',o.id,'status',o.status,'agent_name',o.agent_name,'instruction_revision',o.instruction_revision,'created_at',o.created_at,'started_at',o.started_at,'updated_at',o.updated_at)),'[]'::jsonb) FROM agent_operations o WHERE o.run_id=r.id),
      'reviews',(SELECT coalesce(jsonb_agg(to_jsonb(v)),'[]'::jsonb) FROM research_reviews v JOIN research_artifacts a ON a.id=v.draft_id WHERE a.run_id=r.id),
      'passages',(SELECT coalesce(jsonb_agg(to_jsonb(p)),'[]'::jsonb) FROM research_passages p JOIN research_packet_operations o ON o.operation_id=p.operation_id WHERE o.run_id=r.id),
      'checkpoints',(SELECT coalesce(jsonb_agg(to_jsonb(c)),'[]'::jsonb) FROM research_checkpoints c JOIN research_packet_operations o ON o.operation_id=c.operation_id WHERE o.run_id=r.id),
      'snapshots',(SELECT coalesce(jsonb_agg(to_jsonb(s)),'[]'::jsonb) FROM research_snapshots s WHERE s.run_id=r.id),
      'seals',(SELECT coalesce(jsonb_agg(to_jsonb(s)),'[]'::jsonb) FROM research_snapshot_seals s WHERE s.run_id=r.id),
      'budgets',(SELECT coalesce(jsonb_agg(to_jsonb(b)),'[]'::jsonb) FROM research_packet_budgets b WHERE b.run_id=r.id))
      FROM runs r WHERE r.id='{run_id}' AND r.owner='c582b58e-fc7d-446e-9a18-7c75d97c8801';"""
    result = subprocess.run(['kubectl','-n','databases','exec','pg-ai-4','-c','postgres','--','psql','-X','-qAt','-v','ON_ERROR_STOP=1','-U','postgres','-d','agent_platform','-c',sql], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=45)
    value = json.loads(result.stdout)
    value['evaluation'] = evaluate_evidence(value)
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
    parser.add_argument('--budget', type=int, default=7200)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--execute', action='store_true', help='Create exactly one owner-visible benchmark after explicit rollout GO')
    action.add_argument('--capture-evidence', action='store_true', help='Read-only private PostgreSQL provenance capture for the saved benchmark UUID')
    action.add_argument('--snapshot', action='store_true', help='GET-only snapshot of the saved benchmark identity')
    parser.add_argument('--wait', type=int, default=0, help='Observe saved run for at most this many seconds; no automatic cancellation')
    args = parser.parse_args()
    if not 300 <= args.budget <= 7200 or not 0 <= args.wait <= 10800:
        parser.error('budget must be 300..7200; wait must be 0..10800')
    args.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(args.cache, 0o700)
    baseline = json.loads((args.cache / 'baseline-private.json').read_text())
    prepared = prepare(baseline, args.budget)
    prepared_path = args.cache / 'request-private.json'
    if prepared_path.exists() and json.loads(prepared_path.read_text()) != prepared:
        if (args.cache / 'submission-private.json').exists():
            raise RuntimeError('prepared input changed after submission identity was saved')
    private_write(prepared_path, prepared)
    comparison = {'schema_version': 1, 'legacy_runs': [{'id': run['id'], 'status': run['state']['status'], 'profile': run['state']['request']['profile'], 'artifact_shape': [artifact_shape(artifact) for artifact in run['artifacts']], 'evidence_metrics': 'not captured by legacy protocol'} for run in baseline['runs']], 'evaluation_dimensions': ['Explicitly unknown basement area and bath count remain variables', 'Baseline and upgrades share one nonduplicated scope', 'Dollars per unit and conditional comparisons when totals are not justified', 'Claims link to copied source passages and exact quote/hash support', 'Coverage, source availability and claim validity remain separate', 'Provisional report available before final deadline', 'Typed stop reason and durable evidence surviving timeout/restart'], 'quality_caveat': 'Rubric requires independent human review; no automatic quality score or unsupported truth claim.'}
    private_write(args.cache / 'comparison-private.json', comparison)
    if args.capture_evidence:
        state = json.loads((args.cache / 'submission-private.json').read_text())
        if not state.get('run_id'):
            raise RuntimeError('saved benchmark identity is not confirmed; refusing evidence capture')
        evidence = capture_evidence(state['run_id'])
        private_write(args.cache / 'evidence-private.json', evidence)
        print(json.dumps({'run_id':state['run_id'], 'evaluation':evidence['evaluation']}))
        return
    if not (args.execute or args.snapshot):
        print(json.dumps({'result': 'PREPARED_ONLY', 'request_sha256': prepared['request_sha256'], 'answered_rounds': len(prepared['answered_clarification_ids']), 'explicit_unknown_rounds': len(prepared['unanswered_clarification_ids']), 'fanout': 4, 'live_requests_sent': 0}))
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
            print(json.dumps({'run_id': state['run_id'], 'status': observed['run']['state']['status'], 'phase': observed['progress'].get('phase'), 'artifacts': len(observed['artifacts']), 'snapshot_saved': True}), flush=True)
            if observed['run']['state']['status'] in ('completed', 'failed', 'cancelled') or time.monotonic() >= deadline:
                return
            time.sleep(min(15, max(0, deadline - time.monotonic())))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as error:
        # Keep private prompt, response and credentials out of error output.
        raise SystemExit('Housing benchmark failed; inspect private fixture/state and HTTP status locally. ' + (str(error) if isinstance(error, RuntimeError) else type(error).__name__))
