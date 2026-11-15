"""Isolated PostgreSQL + fake Kagent test; run with dev/shell.nix, no live calls."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.error
import urllib.request

# These direct activity calls intentionally exercise retained pre-v4 protocol
# compatibility. New Temporal workflows are covered by tests/e2e_local.py.
repo = Path(__file__).resolve().parents[5]
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
stack_module = load('stack', repo / 'scripts/ai/agent-platform/dev/stack.py')
checks = load('checks', repo / 'apps/agent-platform/tests/e2e_local.py')
fixture_cache = Path.home() / '.cache/agent-platform/tmp'
fixture_cache.mkdir(parents=True, exist_ok=True)
original = (repo / 'scripts/ai/agent-platform/dev/mock_kagent.py').read_text()
old = "                if 'plan' in agent: answer = {'tasks': ['Examine the evidence']}\n                elif 'research' in agent: answer = {'finding': 'Fixture finding with a traceable source.'}"
new = '''                if 'repair' in agent:
                    prior = json.loads(prompt['original_artifact'])
                    answer = dict(prior)
                    answer['sources'] = prior['sources'][:8]
                    if 'BAD_REPAIR' in prior['finding']: answer['finding'] = 'invented claim'
                elif 'plan' in agent: answer = {'tasks': ['Examine the evidence']}
                elif 'research' in agent:
                    answer = {'finding': 'BAD_REPAIR' if 'BAD_REPAIR' in payload else 'Fixture finding',
                              'sources': [{'url':f'https://example.org/{i}','title':f'Source {i}'} for i in range(9)],
                              'limitations': ['not independently checked']}
'''.rstrip('\n')
if old not in original:
    raise RuntimeError('fixture contract changed')

def activity(stack, run_id, brief, key):
    payload = {'run_id':run_id,'phase':'research','brief':{'revision':1,'instructions':[brief]},
               'cycle':1,'task':'Find relevant evidence','findings':[],'feedback':[],'draft_id':None}
    req = urllib.request.Request(stack.env['RESEARCH_ACTIVITY_URL'], method='POST',
        headers={'Authorization':'Bearer '+stack.env['RESEARCH_ACTIVITY_TOKEN'], 'Idempotency-Key':key,
                 'Content-Type':'application/json'}, data=json.dumps(payload).encode())
    try:
        with urllib.request.urlopen(req, timeout=35) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())

def db(stack, query):
    return subprocess.check_output(['psql',stack.env['DATABASE_URL'],'-Atc',query],env=stack.env,text=True).strip()

with tempfile.TemporaryDirectory(prefix='research-repair-fixture-', dir=fixture_cache) as tmp:
    fixture = Path(tmp)
    rendered = original.replace(old, new)
    rendered = rendered.replace("'cancelled': False, 'message_id': msgid", "'cancelled': 'FAIL_TERMINAL' in payload, 'message_id': msgid")
    (fixture / 'mock_kagent.py').write_text(rendered)
    stack_module.HERE = fixture
    stack = stack_module.Stack()
    stack.env.update({'TEST_MODE':'false','RESEARCH_ALLOW_UNVERIFIED_REPORTS':'true','RESEARCH_REPAIR_AGENT':'fixture-repair'})
    success = False
    try:
        stack.start()
        stack.stop('dispatcher'); stack.stop('worker')
        for brief, expected in [('GOOD_REPAIR',200),('BAD_REPAIR',422),('FAIL_TERMINAL',422)]:
            run_id = checks.create(stack, brief)
            db(stack, f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{run_id}'")
            first = activity(stack,run_id,brief,'same-operation')
            second = activity(stack,run_id,brief,'same-operation')
            assert first[0] == expected and second == first, (first,second)
            if expected == 200:
                finding=json.loads(first[1]['finding'])
                assert len(finding['sources']) == 8 and finding['finding'] == 'Fixture finding'
                assert finding['limitations'] == ['not independently checked']
            else:
                assert first[1] == {'error':{'code':'INVALID_AGENT_OUTPUT','retryable':False}}
            count = '1' if brief == 'FAIL_TERMINAL' else '2'
            repairs = '0' if brief == 'FAIL_TERMINAL' else '1'
            assert db(stack,f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}'") == count
            assert db(stack,f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-repair-1' AND status='completed'") == repairs
            assert db(stack,"SELECT count(*) FROM permits WHERE holder IS NOT NULL") == '0'
        print('PASS: durable one-attempt tool-free repair, idempotent replay, invented-output rejection, and terminal permit release')
        success = True
    finally:
        stack.close(success)
