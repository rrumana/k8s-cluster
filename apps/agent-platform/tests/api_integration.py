"""Exercise the real API against an isolated PostgreSQL database; no cluster access."""
import concurrent.futures
import json
import hashlib
import subprocess
import os
import urllib.error
import urllib.request

BASE = os.environ.get('TEST_API_URL', 'http://127.0.0.1:18080')
TOKEN = 'integration-test-token-not-a-production-secret'

def request(path, data=None, key=None, token=TOKEN, owner='test-owner', method=None):
    headers = {'Authorization': 'Bearer ' + token, 'X-Agent-Owner': owner}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    if key:
        headers['Idempotency-Key'] = key
    req = urllib.request.Request(BASE + '/api/agent-platform/v1' + path,
        data=None if data is None else json.dumps(data).encode(), headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw.decode()
        return error.code, body

assert request('/runs', token='wrong')[0] == 401
assert request('/runs', owner='someone-else')[0] == 401
payload = {'kind':'research', 'brief':'Compare documented guarantees'}
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
    replies = list(executor.map(lambda _: request('/runs', payload, 'same-request'), range(8)))
assert sum(status == 201 for status, _ in replies) == 1, replies
assert all(status in (200,201) for status, _ in replies), replies
ids = {body['id'] for _, body in replies}
assert len(ids) == 1
run_id = ids.pop()
assert request('/runs', dict(payload, brief='Different'), 'same-request')[0] == 409
path = '/runs/' + run_id + '/commands'
command = {'type':'instruct', 'text':'Include uncertainty'}
assert request(path, command, 'correction')[0] == 200
assert request(path, command, 'correction')[0] == 200
state = request('/runs/' + run_id)[1]['state']
assert state['revision'] == 2 and len(state['instructions']) == 2
assert state['request']['profile'] == {'fanout':14,'budget_seconds':7200,'review_cycles':3}
assert request('/runs/' + run_id + '/progress', owner='someone-else')[0] == 401
assert request('/runs/' + run_id + '/title', {'title':'Bad\nTitle'})[0] == 400
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
    title_replies = list(executor.map(lambda _: request('/runs/' + run_id + '/title', {'title':'Documented guarantees'}), range(8)))
assert all(status == 200 and body['title'] == 'Documented guarantees' for status, body in title_replies)
assert request('/runs/' + run_id + '/title', {'title':'Another title'})[0] == 409
assert request('/runs/' + run_id)[1]['state'] == state
assert request('/runs', payload, 'same-request')[1]['title'] == 'Documented guarantees'
assert any(r['id'] == run_id and r['title'] == 'Documented guarantees' for r in request('/runs')[1])
assert request(path, command, 'correction')[1]['title'] == 'Documented guarantees'

def sql(statement):
    subprocess.run(['psql', os.environ['DATABASE_URL'], '-v', 'ON_ERROR_STOP=1', '-q', '-c', statement], check=True, stdout=subprocess.DEVNULL)
def receipt(key, phase, revision, task=None, response=None, cycle=1, wrapping_up=False):
    body = {'phase':phase,'cycle':cycle,'brief':{'revision':revision},'task':task}
    if wrapping_up: body['wrapping_up'] = True
    request_json = json.dumps(body).replace("'", "''")
    response_sql = 'NULL' if response is None else "'" + json.dumps(response).replace("'", "''") + "'::jsonb"
    sql(f"INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES ('{run_id}','{key}','{request_json}'::jsonb,{response_sql})")
receipt('old-plan', 'plan', 1, response={'tasks':['Stale task']})
receipt('old-finalize', 'finalize', 1, response={'partial':True,'gaps':['Stale gap']}, wrapping_up=True)
receipt('plan', 'plan', 2, response={'tasks':['First task','First task','Second task','Third task']})
receipt('first', 'research', 2, task='First task', response={'finding':'private finding'})
receipt('second', 'research', 2, task='Second task')
step = 'phase-' + hashlib.sha256(b'second').hexdigest()
sql(f"INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,instruction_revision) VALUES ('99999999-0000-4000-8000-000000000001','{run_id}','{step}','progress-session','progress-message','running','kagent','researcher',decode(repeat('00',32),'hex'),2)")
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['revision'] == 2 and progress['phase'] == 'research' and progress['cycle'] == 1, progress
assert progress['counts'] == {'planned':4,'active':1,'completed':1}, progress
assert progress['max_concurrency'] == 14 and progress['wrapping_up'] is False, progress
assert progress['latest_artifact'] is None, progress
assert progress['tasks'] == [{'label':'First task','status':'completed','type':'research'},{'label':'First task','status':'planned','type':'research'},{'label':'Second task','status':'active','type':'research'},{'label':'Third task','status':'planned','type':'research'}], progress
assert 'private finding' not in json.dumps(progress) and 'Stale task' not in json.dumps(progress)
assert request('/runs/' + run_id)[1]['state'] == state
# A remote terminal task is only received until its output has a valid receipt.
# Pending, ambiguous and cancelling operations must not inflate active work.
for operation_status, visible_status in (
    ('completed', 'received'), ('uncertain', 'unconfirmed'),
    ('prepared', 'queued'), ('submitted', 'unconfirmed'),
    ('cancelling', 'cancelling'), ('failed', 'failed'), ('cancelled', 'cancelled'),
):
    sql(f"UPDATE agent_operations SET status='{operation_status}' WHERE run_id='{run_id}' AND step_key='{step}'")
    status, progress = request('/runs/' + run_id + '/progress')
    assert status == 200 and progress['tasks'][2] == {'label':'Second task', 'status':visible_status,'type':'research'}, progress
    assert progress['counts'] == {'planned':4,'active':0,'completed':1}, progress
# A running operation from a superseded instruction revision is not current work.
sql(f"UPDATE agent_operations SET status='running',instruction_revision=1 WHERE run_id='{run_id}' AND step_key='{step}'")
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['tasks'][2] == {'label':'Second task','status':'pending','type':'research'}, progress
assert progress['counts'] == {'planned':4,'active':0,'completed':1}, progress
assert 'Stale task' not in json.dumps(progress)
# A valid phase receipt is authoritative even when the operation projection lags.
sql(f"UPDATE agent_operations SET status='failed',instruction_revision=2 WHERE run_id='{run_id}' AND step_key='{step}'")
sql(f"UPDATE research_phase_receipts SET response='{{\"finding\":\"private second finding\"}}'::jsonb WHERE run_id='{run_id}' AND idempotency_key='second'")
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['tasks'][2] == {'label':'Second task','status':'completed','type':'research'}, progress
assert progress['counts'] == {'planned':4,'active':0,'completed':2}, progress
assert 'private second finding' not in json.dumps(progress)
assert request('/runs/' + run_id)[1]['state'] == state
# Planning task count is independent of the concurrent investigator ceiling.
tasks = ['First task','First task','Second task','Third task'] + [f'Additional task {n}' for n in range(16)]
receipt('large-plan', 'plan', 2, response={'tasks':tasks}, cycle=2)
receipt('finalize', 'finalize', 2, cycle=2)
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['phase'] == 'finalize' and progress['wrapping_up'] is False, progress
receipt('soft-finalize', 'finalize', 2, cycle=2, wrapping_up=True)
assert request('/runs/' + run_id + '/progress')[1]['wrapping_up'] is True
assert progress['counts'] == {'planned':20,'active':0,'completed':0} and len(progress['tasks']) == 20, progress
# Drafts remain owner-readable without being promoted to a published report.
draft_id = '77777777-0000-4000-8000-000000000001'
draft = {'markdown':'private draft markdown','partial':True,'gaps':['Unfinished source reading']}
draft_json = json.dumps(draft).replace("'", "''")
sql(f"INSERT INTO research_artifacts(id,run_id,revision,kind,content,digest,test_only) VALUES ('{draft_id}','{run_id}',2,'draft','{draft_json}'::jsonb,repeat('a',64),false)")
status, artifacts = request('/runs/' + run_id + '/artifacts')
assert status == 200 and len(artifacts) == 1 and artifacts[0]['kind'] == 'draft', artifacts
assert artifacts[0]['partial'] is True and artifacts[0]['gaps'] == draft['gaps'], artifacts
assert 'private draft markdown' not in json.dumps(artifacts)
status, stored_draft = request('/artifacts/' + draft_id)
assert status == 200 and stored_draft['content'] == draft and stored_draft['partial'] is True, stored_draft
assert stored_draft['gaps'] == draft['gaps']
assert request('/artifacts/' + draft_id, token='wrong')[0] == 401
status, progress = request('/runs/' + run_id + '/progress')
assert progress['latest_artifact'] == {'id':draft_id,'kind':'draft','partial':True,'gaps':draft['gaps']}, progress
assert 'private draft markdown' not in json.dumps(progress)
assert request('/runs/' + run_id)[1]['state'] == state
# Later creation of an old-revision draft cannot replace current progress metadata.
stale_draft_id = '77777777-0000-4000-8000-000000000002'
sql(f"INSERT INTO research_artifacts(id,run_id,revision,kind,content,digest,test_only) VALUES ('{stale_draft_id}','{run_id}',1,'draft','{{}}',repeat('b',64),false)")
assert request('/runs/' + run_id + '/progress')[1]['latest_artifact']['id'] == draft_id
assert request('/artifacts/' + stale_draft_id)[1]['partial'] is False
assert request('/artifacts/' + stale_draft_id)[1]['gaps'] == []
# A refinement round can plan only editing work; roles remain distinct even for
# the same label that appeared in the earlier research round.
receipt('followup-plan', 'plan', 2, response={'tasks':[], 'edit_tasks':['First task','Rewrite transitions'],'rewrite_required':False}, cycle=3)
receipt('edit-first', 'edit', 2, task='First task', response={'proposal_id':draft_id}, cycle=3)
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['phase'] == 'edit' and progress['cycle'] == 3 and progress['wrapping_up'] is True, progress
assert progress['counts'] == {'planned':2,'active':0,'completed':1}, progress
assert progress['counts_by_type'] == {'research':{'planned':0,'active':0,'completed':0},'edit':{'planned':2,'active':0,'completed':1}}, progress
assert progress['tasks'] == [{'label':'First task','status':'completed','type':'edit'},{'label':'Rewrite transitions','status':'planned','type':'edit'}], progress
receipt('assemble', 'assemble', 2, response={'draft_id':draft_id}, cycle=3)
assert request('/runs/' + run_id + '/progress')[1]['phase'] == 'assemble'
receipt('fallback-draft', 'draft', 2, response={'draft_id':draft_id}, cycle=3)
assert request('/runs/' + run_id + '/progress')[1]['phase'] == 'draft'
receipt('followup-review', 'review', 2, response={'approved':False}, cycle=3)
assert request('/runs/' + run_id + '/progress')[1]['phase'] == 'review'
# Identical labels in a mixed plan cannot complete the wrong kind of work.
receipt('mixed-plan', 'plan', 2, response={'tasks':['Shared label'],'edit_tasks':['Shared label'],'rewrite_required':False}, cycle=4)
receipt('mixed-research', 'research', 2, task='Shared label', response={'finding':'private mixed finding'}, cycle=4)
receipt('mixed-edit', 'edit', 2, task='Shared label', cycle=4)
status, progress = request('/runs/' + run_id + '/progress')
assert status == 200 and progress['counts_by_type'] == {'research':{'planned':1,'active':0,'completed':1},'edit':{'planned':1,'active':0,'completed':0}}, progress
assert progress['tasks'] == [{'label':'Shared label','status':'completed','type':'research'},{'label':'Shared label','status':'pending','type':'edit'}], progress
assert 'private mixed finding' not in json.dumps(progress)
receipt('late-prior-review', 'review', 2, response={'approved':False}, cycle=3)
assert request('/runs/' + run_id + '/progress')[1]['phase'] == 'edit', 'older cycle must not replace newer work'
foreign_id = '88888888-0000-4000-8000-000000000001'
sql(f"INSERT INTO runs(id,owner,idempotency_key,request,state) VALUES ('{foreign_id}','another-owner','foreign','{{}}','{{}}')")
assert request('/runs/' + foreign_id + '/progress')[0] == 404
assert request('/runs/' + foreign_id + '/title', {'title':'No access'})[0] == 404
foreign_artifact_id = '77777777-0000-4000-8000-000000000003'
sql(f"INSERT INTO research_artifacts(id,run_id,revision,kind,content,digest,test_only) VALUES ('{foreign_artifact_id}','{foreign_id}',1,'draft','{{}}',repeat('c',64),false)")
assert request('/runs/' + foreign_id + '/artifacts')[0] == 404
assert request('/artifacts/' + foreign_artifact_id)[0] == 404
assert request(path, {'type':'publish','digest':'a'*64,'revision':2}, 'forbidden')[0] == 422
assert request(path, {'type':'cancel'}, 'cancel')[0] == 200
assert request('/runs/' + run_id)[1]['state']['status'] == 'cancelling'
assert request(path, {'type':'resume'}, 'resume')[0] == 409
status, memory = request('/memories', {'content':'Prefers primary sources', 'scope':'public', 'provenance':{'run_id':run_id}}, key='memory-create')
assert status == 201
memory_path = '/memories/' + memory['id']
assert request(memory_path + '/confirm', {}, key='memory-confirm', method='POST')[0] == 204
assert request('/memories')[1][0]['confirmed'] is True
assert request(memory_path, key='memory-delete', method='DELETE')[0] == 204
assert request('/memories')[1] == []
print('API integration passed: auth, concurrent idempotency, corrections, cancellation, memory lifecycle')

assert request('/memories', {'content':'Prefers primary sources', 'scope':'public', 'provenance':{'run_id':run_id}}, key='memory-create')[0] == 200
assert request('/memories')[1] == [], 'retry must not resurrect deleted memory'
sql(f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"failed\"') WHERE id='{run_id}'")
assert request('/runs/' + run_id)[1]['state']['artifact_id'] is None
assert request('/artifacts/' + draft_id)[1]['kind'] == 'draft', 'failed run must retain readable unpublished drafts'
