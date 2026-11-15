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
assert progress['clock_started'] is True and progress['research_started_at'] is None, 'legacy elapsed fallback missing'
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

# Planner questions are owner-scoped, revision-fenced, and answered once even
# when concurrent HTTP retries race the same durable signal.
clarify_status, clarify_run = request('/runs', {'kind':'research','brief':'Clarification fixture'}, 'clarify-run')
assert clarify_status == 201
clarify_run_id = clarify_run['id']
clarify_base = '/runs/' + clarify_run_id + '/clarification'
assert request(clarify_base) == (200, None)
assert request('/runs/' + clarify_run_id + '/progress')[1]['clock_started'] is False
question_id = '66666666-0000-4000-8000-000000000001'
questions = ['What conditioned floor area should the comparison use?', 'Which garage baseline should stay constant?']
question_json = json.dumps(questions).replace("'", "''")
sql(f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{clarify_run_id}'")
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{question_id}','{clarify_run_id}',1,'{question_json}'::jsonb)")
status, pending = request(clarify_base)
assert status == 200 and pending['id'] == question_id and pending['revision'] == 1 and pending['questions'] == questions
assert request(clarify_base, owner='someone-else')[0] == 401
assert request('/runs/' + foreign_id + '/clarification')[0] == 404
status, progress = request('/runs/' + clarify_run_id + '/progress')
assert status == 200 and progress['phase'] == 'clarify' and progress['awaiting_input'] is True
assert progress['clock_started'] is False and progress['research_started_at'] is None
sql(f"INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES ('{clarify_run_id}','preflight','{{\"phase\":\"clarify\",\"cycle\":1,\"brief\":{{\"revision\":1}}}}','{{}}')")
assert questions[0] not in json.dumps(progress), 'questions are fetched through their scoped endpoint'
assert request('/runs/' + clarify_run_id)[1]['awaiting_input'] is True
assert next(r for r in request('/runs')[1] if r['id'] == clarify_run_id)['awaiting_input'] is True
answer_path = clarify_base + '/' + question_id
assert request(answer_path, {'answer':''}, 'empty-answer')[0] == 400
assert request(answer_path, {'answer':'x'*65537}, 'oversized-answer')[0] == 400
assert request(answer_path, {'answer':'No access'}, 'wrong-answer-owner', owner='someone-else')[0] == 401
assert request('/runs/' + foreign_id + '/clarification/' + question_id, {'answer':'No access'}, 'wrong-answer-run')[0] == 404
assert request(clarify_base + '/66666666-0000-4000-8000-000000000099', {'answer':'Wrong question'}, 'wrong-question')[0] == 404
answer = {'answer':'Use 2400 conditioned square feet and the same oversized attached garage in both cases.'}
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
    answers = list(executor.map(lambda _: request(answer_path, answer, 'same-answer'), range(8)))
assert all(status == 200 and body['state']['revision'] == 2 for status, body in answers), answers
assert request(clarify_base) == (200, None)
assert request('/runs/' + clarify_run_id)[1]['awaiting_input'] is False
assert request('/runs/' + clarify_run_id + '/progress')[1]['awaiting_input'] is False
assert request('/runs/' + clarify_run_id + '/progress')[1]['clock_started'] is False
sql(f"INSERT INTO research_phase_receipts(run_id,idempotency_key,request,response) VALUES ('{clarify_run_id}','scoped-plan','{{\"phase\":\"plan\",\"cycle\":1,\"brief\":{{\"revision\":2}}}}','{{\"tasks\":[]}}')")
assert request('/runs/' + clarify_run_id + '/progress')[1]['clock_started'] is False, 'old-revision preflight marker lost'
sql(f"INSERT INTO run_events(run_id,kind,payload,created_at) VALUES ('{clarify_run_id}','research_started','{{\"revision\":2}}','2026-01-01T00:10:00Z')")
clock = request('/runs/' + clarify_run_id + '/progress')[1]
assert clock['clock_started'] is True and clock['started_at'] == clock['research_started_at'] and clock['started_at'].startswith('2026-01-01 00:10:00')
sql(f"DO $$ BEGIN IF (SELECT count(*) FROM outbox WHERE run_id='{clarify_run_id}' AND operation='command') <> 1 OR (SELECT count(*) FROM commands WHERE run_id='{clarify_run_id}') <> 1 OR NOT (SELECT answered_at IS NOT NULL AND answer IS NOT NULL FROM research_clarifications WHERE id='{question_id}') THEN RAISE EXCEPTION 'answer dispatch duplicated or incomplete'; END IF; END $$")
assert request(answer_path, {'answer':'A different answer'}, 'different-answer')[0] == 409
assert request('/runs/' + clarify_run_id + '/commands', {'type':'instruct','text':'Keep the original finish quality'}, 'later-instruction')[0] == 200
assert request(answer_path, answer, 'answer-recovery-after-revision')[1]['state']['revision'] == 3
sql(f"INSERT INTO run_events(run_id,kind,payload,created_at) VALUES ('{clarify_run_id}','research_started','{{\"revision\":3}}','2026-01-01T00:20:00Z')")
assert request('/runs/' + clarify_run_id + '/progress')[1]['research_started_at'] == clock['research_started_at'], 'later revision restarted elapsed clock'
# A question superseded by another owner instruction cannot revise the new brief.
stale_question = '66666666-0000-4000-8000-000000000002'
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{stale_question}','{clarify_run_id}',2,'[\"Superseded question\"]')")
assert request(clarify_base) == (200, None)
assert request(clarify_base + '/' + stale_question, {'answer':'Too late'}, 'stale-question')[0] == 409
# Two different answers must not both commit, even with distinct request keys.
race_question = '66666666-0000-4000-8000-000000000003'
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{race_question}','{clarify_run_id}',3,'[\"Choose one scenario\"]')")
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
    raced = list(executor.map(lambda n: request(clarify_base + '/' + race_question, {'answer':f'Scenario {n}'}, f'race-answer-{n}'), [1,2]))
assert sorted(status for status, _ in raced) == [200,409], raced
assert request('/runs/' + clarify_run_id)[1]['state']['revision'] == 4
# A reused command key cannot answer a fresh question or silently advance state.
collision_question = '66666666-0000-4000-8000-000000000004'
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{collision_question}','{clarify_run_id}',4,'[\"Another question\"]')")
assert request(clarify_base + '/' + collision_question, {'answer':'New answer'}, 'later-instruction')[0] == 409
assert request('/runs/' + clarify_run_id + '/commands', {'type':'cancel'}, 'cancel-clarification')[0] == 200
assert request(clarify_base + '/' + collision_question, {'answer':'After cancel'}, 'cancelled-answer')[0] == 409
# Recovery of an already committed answer remains safe after cancellation.
assert request(answer_path, answer, 'recover-cancelled')[1]['state']['revision'] == 4

# Search uses the existing owner-filtered full-text index, excludes unconfirmed
# and expired entries, caps results, and never auto-injects them into a run.
for index in range(10):
    status, memory = request('/memories', {'content':f'Solar preference fixture {index}', 'scope':'private', 'provenance':{'source':'integration'}}, key=f'search-memory-{index}')
    assert status == 201
    assert request('/memories/' + memory['id'] + '/confirm', {}, key=f'search-confirm-{index}', method='POST')[0] == 204
status, unconfirmed = request('/memories', {'content':'Solar unconfirmed private fixture', 'scope':'private', 'provenance':{}}, key='search-unconfirmed')
assert status == 201
sql("INSERT INTO memories(id,owner,scope,content,provenance,confirmed,expires_at) VALUES ('55555555-0000-4000-8000-000000000001','another-owner','private','Solar foreign owner','{}',true,NULL),('55555555-0000-4000-8000-000000000002','test-owner','private','Solar expired fixture','{}',false,now()-interval '1 second')")
status, matches = request('/memories/search?q=solar')
assert status == 200 and len(matches) == 8 and all(m['confirmed'] and m['scope'] == 'private' for m in matches), matches
assert all('foreign' not in m['content'] and 'expired' not in m['content'] and 'unconfirmed' not in m['content'] for m in matches)
assert request('/memories/search?q=solar', owner='another-owner')[0] == 401
assert request('/memories/search?q=')[0] == 400
assert request('/memories/search?q=' + 'x'*513)[0] == 400
assert request('/memories/search?q=unmatched')[1] == []
assert request('/runs/' + clarify_run_id)[1]['state']['instructions'][-1] in ['Scenario 1','Scenario 2'], 'memory search modified instructions'
print('Clarification and memory-search integration passed: concurrency, stale answers, recovery, owner isolation, bounded explicit context.')

# Failed scheduled preflights carry an actionable owner-scoped reason and the
# exact unresolved questions. A newer old-revision event must not replace it.
schedule_id = '44444444-0000-4000-8000-000000000001'
sql(f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"failed\"') WHERE id='{clarify_run_id}'")
sql(f"INSERT INTO proactive_schedules(id,owner,create_key,request,name,interval_seconds,state) VALUES ('{schedule_id}','test-owner','inbox-clarification','{{}}','Needs detail',3600,'paused')")
sql(f"INSERT INTO proactive_inbox(id,owner,schedule_id,run_id,title,status,test_only) VALUES ('{clarify_run_id}','test-owner','{schedule_id}','{clarify_run_id}','Needs detail','failed',false)")
sql(f"INSERT INTO run_events(run_id,kind,payload) VALUES ('{clarify_run_id}','failed','{{\"revision\":4,\"reason\":\"clarification_required\"}}'),('{clarify_run_id}','failed','{{\"revision\":3,\"reason\":\"wrong_revision\"}}')")
status, inbox = request('/inbox')
assert status == 200 and len(inbox) == 1 and inbox[0]['reason'] == 'clarification_required', inbox
assert inbox[0]['clarification']['id'] == collision_question and inbox[0]['clarification']['questions'] == ['Another question'], inbox
assert inbox[0]['artifact_id'] is None and inbox[0]['status'] == 'failed'
assert request('/inbox', owner='another-owner')[0] == 401
assert request(clarify_base)[1]['id'] == collision_question, 'failed run lost owner-visible unresolved questions'
assert request(clarify_base + '/' + collision_question, {'answer':'Cannot resume failed run'}, 'failed-answer')[0] == 409
print('Research clock and scheduled clarification inbox passed: preflight has no clock, legacy fallback, stable start across revisions, scoped reason/questions.')

# Answered clarification history is durable across revisions and terminal state.
history_path = '/runs/' + clarify_run_id + '/clarifications'
status, history = request(history_path)
assert status == 200 and [q['revision'] for q in history] == [1,2,3,4], history
assert history[0]['questions'] == questions and history[0]['answer'] == answer['answer'] and history[0]['answered_at']
assert history[1]['answer'] is None and history[1]['questions'] == ['Superseded question']
assert history[2]['answer'] in ['Scenario 1','Scenario 2'] and history[2]['answered_at']
assert history[3]['answer'] is None
assert request(history_path, owner='someone-else')[0] == 401
assert request('/runs/' + foreign_id + '/clarifications')[0] == 404
assert request(answer_path, answer, 'history-replay')[0] == 200
assert request(history_path)[1] == history, 'retry duplicated or changed Q&A history'

status, timeline = request('/runs', {'kind':'research','brief':'Conversation history fixture'}, 'history-run')
assert status == 201
timeline_id = timeline['id']; timeline_path = '/runs/' + timeline_id
assert request(timeline_path + '/clarifications') == (200, [])
sql(f"UPDATE runs SET state=jsonb_set(state,'{{status}}','\"running\"') WHERE id='{timeline_id}'")
first_q = '33333333-0000-4000-8000-000000000001'
second_q = '33333333-0000-4000-8000-000000000002'
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{first_q}','{timeline_id}',1,'[\"First question\"]')")
assert request(timeline_path + '/clarification/' + first_q, {'answer':'Same exact text'}, 'history-answer-1')[0] == 200
assert request(timeline_path + '/commands', {'type':'instruct','text':'Same exact text'}, 'history-generic-instruction')[0] == 200
sql(f"INSERT INTO research_clarifications(id,run_id,revision,questions) VALUES ('{second_q}','{timeline_id}',3,'[\"Second question\"]')")
exact_answer = '  Second answer\nwith exact spacing  '
assert request(timeline_path + '/clarification/' + second_q, {'answer':exact_answer}, 'history-answer-2')[0] == 200
status, timeline_history = request(timeline_path + '/clarifications')
assert status == 200 and [q['revision'] for q in timeline_history] == [1,3]
instructions = request(timeline_path)[1]['state']['instructions']
assert instructions == ['Conversation history fixture','Same exact text','Same exact text',exact_answer]
assert all(instructions[q['revision']] == q['answer'] for q in timeline_history), 'answer must bind to its exact instruction position, not matching text elsewhere'
assert timeline_history[1]['answer'] == exact_answer

# Planner substeps follow the deterministic chain, never an earlier poll's later
# updated_at. Legacy NULL timings remain unknown rather than fabricated starts.
plan_key = 'visible-planning-chain'
plan_step = 'phase-' + hashlib.sha256(plan_key.encode()).hexdigest()
sql(f"INSERT INTO research_phase_receipts(run_id,idempotency_key,request) VALUES ('{timeline_id}','{plan_key}','{{\"phase\":\"plan\",\"cycle\":1,\"brief\":{{\"revision\":4}}}}')")
for index, (suffix, status, started) in enumerate([('', 'completed', '12:00'),('-scope-audit-1','completed','12:05'),('-planner-retry-1','running','12:10')]):
    op_id = f'22222222-0000-4000-8000-{index+1:012d}'
    sql(f"INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,instruction_revision,created_at,started_at,updated_at) VALUES ('{op_id}','{timeline_id}','{plan_step}{suffix}','timing-session-{index}','timing-message-{index}','{status}','kagent','planner',decode(repeat('00',32),'hex'),4,'2026-01-01 {started}:00Z','2026-01-01 {started}:00Z','2026-01-01 12:11:00Z')")
step = request(timeline_path + '/progress')[1]['current_step']
assert step['stage'] == 'plan_correction' and step['attempt'] == 2 and step['status'] == 'running' and step['started_at'].startswith('2026-01-01 12:10'), step
sql(f"UPDATE agent_operations SET updated_at='2026-01-01 13:00:00Z' WHERE run_id='{timeline_id}' AND step_key='{plan_step}'")
assert request(timeline_path + '/progress')[1]['current_step'] == step
sql(f"INSERT INTO agent_operations(id,run_id,step_key,session_request_id,message_id,status,agent_namespace,agent_name,request_sha256,instruction_revision,created_at,started_at) VALUES ('22222222-0000-4000-8000-000000000004','{timeline_id}','{plan_step}-planner-retry-1-scope-audit-1','timing-audit-session','timing-audit-message','prepared','kagent','auditor',decode(repeat('00',32),'hex'),4,NULL,NULL)")
step = request(timeline_path + '/progress')[1]['current_step']
assert step['stage'] == 'scope_review' and step['attempt'] == 2 and step['status'] == 'prepared' and step['created_at'] is None and step['started_at'] is None, step
sql(f"UPDATE agent_operations SET instruction_revision=3 WHERE id='22222222-0000-4000-8000-000000000004'")
assert request(timeline_path + '/progress')[1]['current_step']['stage'] == 'plan_correction'
assert request(timeline_path + '/progress', owner='someone-else')[0] == 401
print('Persistent Q&A history and planner substages passed: exact answer positions, auth, idempotency, legacy NULL timing, fixed chain and revision exclusion.')
