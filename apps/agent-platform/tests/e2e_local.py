"""Black-box local workflow integration; driven by scripts/ai/agent-platform/dev/run.sh."""
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid


def request(stack, path, method='GET', body=None, key=None, headers=None):
    hdr = {'Authorization': 'Bearer ' + stack.env['BRIDGE_TOKEN'], 'X-Agent-Owner': stack.env['OWNER_SUBJECT']}
    if headers: hdr.update(headers)
    if key: hdr['Idempotency-Key'] = key
    if body is not None: hdr['Content-Type'] = 'application/json'
    req = urllib.request.Request(stack.api + '/api/agent-platform/v1' + path, method=method, headers=hdr, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=15) as result:
            data = result.read(); return result.status, json.loads(data) if data else None
    except urllib.error.HTTPError as error:
        data = error.read(); return error.code, json.loads(data) if data else None


def control(stack, path='/control', method='GET'):
    req = urllib.request.Request(stack.mock + path, method=method, data=b'' if method == 'POST' else None)
    with urllib.request.urlopen(req, timeout=5) as res:
        data = res.read(); return json.loads(data) if data else None


def wait_for(label, func, seconds=180):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = func()
        if result: return result
        time.sleep(.25)
    raise AssertionError(f'timed out waiting for {label}')


def create(stack, brief, profile=None):
    status, body = request(stack, '/runs', 'POST', {'kind': 'research', 'brief': brief, 'profile': profile or {'fanout': 2, 'budget_seconds': 300, 'review_cycles': 2}}, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    return body['id']


def run_state(stack, id):
    status, body = request(stack, '/runs/' + id)
    assert status == 200, (status, body)
    return body['state']


def command(stack, id, command):
    status, body = request(stack, '/runs/' + id + '/commands', 'POST', command, key=str(uuid.uuid4()))
    assert status == 200, (status, body)
    return body['state']


def db_count(stack, id, table, extra):
    # All interpolated table/condition fragments are fixed test constants and id is validated.
    id = str(uuid.UUID(id))
    allowed = {('outbox', "operation='start' AND delivered_at IS NULL"), ('run_events', "kind='started'")}
    assert (table, extra) in allowed
    query = f"SELECT count(*) FROM {table} WHERE run_id='{id}' AND {extra}"
    return int(subprocess.check_output(['psql', stack.env['DATABASE_URL'], '-Atc', query], env=stack.env))


def db_value(stack, query):
    # Queries are fixed local test statements; all interpolated IDs are UUIDs.
    return subprocess.check_output(['psql', stack.env['DATABASE_URL'], '-XqAt', '-v', 'ON_ERROR_STOP=1', '-c', query], env=stack.env, text=True).strip()


def scoped_cases(stack):
    dag = create(stack, 'E2E_DAG: obtain complementary fixture evidence with a prerequisite.', {'fanout':2,'budget_seconds':600,'review_cycles':2})
    final = wait_for('scoped DAG report', lambda: (state if (state := run_state(stack, dag))['status'] == 'completed' else None))
    status, report = request(stack, '/artifacts/' + final['artifact_id'])
    assert status == 200 and report['test_only'] is True and report['digest'] == final['approved_digest']
    plan = json.loads(db_value(stack, f"SELECT response::text FROM research_phase_receipts WHERE run_id='{dag}' AND request->>'phase'='plan' ORDER BY created_at LIMIT 1"))
    assert len(plan['work_packets']) == 3 and plan['work_packets'][2]['depends_on'] == ['baseline'], plan
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{dag}' AND agent_name='fixture-scoped-research' AND status='completed'") == '3'
    assert db_value(stack, f"SELECT count(*)=3 AND sum(used)=0 AND min(search_limit)=8 AND max(search_limit)=8 FROM research_search_budgets WHERE run_id='{dag}'") == 't'
    assert db_value(stack, f"SELECT response->>'searches_used' FROM research_phase_receipts WHERE run_id='{dag}' AND request->>'phase'='finalize' ORDER BY created_at LIMIT 1") == '0'
    assert db_value(stack, f"SELECT EXISTS(SELECT 1 FROM research_phase_receipts dependent CROSS JOIN research_phase_receipts baseline WHERE dependent.run_id='{dag}' AND baseline.run_id=dependent.run_id AND dependent.request->'work'->>'id'='dependent' AND baseline.request->'work'->>'id'='baseline' AND dependent.request->'findings' ? (baseline.response->>'finding'))") == 't'
    events = [event for event in control(stack)['events'] if event['run_id'] == dag]
    downstream = [event for event in events if event['packet_id'] == 'dependent']
    assert len(downstream) == 1 and downstream[0]['depends_on'] == ['baseline'] and downstream[0]['prerequisite_findings'] >= 1
    assert all(event['search_limit'] == 8 for event in events if event['phase'] == 'research')
    assert db_value(stack, f"SELECT count(*) FROM run_events WHERE run_id='{dag}' AND kind='research_started'") == '1'
    print('PASS: scoped three-packet DAG, accepted prerequisite evidence, actual budget reservations and zero charged mock searches, exact reviewed publication', flush=True)

    clarification = create(stack, 'E2E_CLARIFY: compare fixture choices without inventing an owner preference.')
    path = '/runs/' + clarification + '/clarification'
    pending = wait_for('owner clarification questions', lambda: request(stack, path)[1])
    assert len(pending['questions']) == 2 and pending['revision'] == 1
    status, progress = request(stack, '/runs/' + clarification + '/progress')
    assert status == 200 and progress['awaiting_input'] is True and progress['clock_started'] is False
    stack.restart_worker()
    time.sleep(1)
    assert request(stack, path)[1]['id'] == pending['id'], 'restart changed the durable question set'
    waiting = [event for event in control(stack)['events'] if event['run_id'] == clarification]
    assert waiting and all(event['phase'] == 'clarify' for event in waiting), waiting
    assert db_value(stack, f"SELECT count(*) FROM research_search_budgets WHERE run_id='{clarification}'") == '0'
    assert db_value(stack, f"SELECT count(*) FROM run_events WHERE run_id='{clarification}' AND kind='research_started'") == '0'
    answer = {'answer':'Use fixture scope A and compare the same baseline footprint.'}
    key = str(uuid.uuid4())
    answer_path = path + '/' + pending['id']
    for _ in range(2):
        status, answered = request(stack, answer_path, 'POST', answer, key=key)
        assert status == 200 and answered['state']['revision'] == 2, (status, answered)
    final = wait_for('answered scoped research', lambda: (state if (state := run_state(stack, clarification))['status'] == 'completed' else None))
    assert final['revision'] == 2 and final['instructions'][-1] == answer['answer'] and final.get('artifact_id'), final
    assert db_value(stack, f"SELECT count(*) FROM outbox WHERE run_id='{clarification}' AND operation='command'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM run_events WHERE run_id='{clarification}' AND kind='research_started'") == '1'
    assert db_value(stack, f"SELECT min(e.created_at)>=max(c.answered_at) FROM run_events e CROSS JOIN research_clarifications c WHERE e.run_id='{clarification}' AND e.kind='research_started' AND c.run_id=e.run_id") == 't'
    events = [event for event in control(stack)['events'] if event['run_id'] == clarification and event['revision'] == 2]
    assert {event['phase'] for event in events} >= {'clarify','plan','research','draft','review'}, events
    assert all(event['owner_clarifications'] == 1 for event in events), 'durable owner Q&A not supplied to every scoped phase'
    assert request(stack, path) == (200, None)
    print('PASS: durable unanswered clarification survives worker restart, no investigators/clock before answer, one idempotent owner signal, Q&A propagated into scoped report', flush=True)


def planner_retry_cases(stack):
    for marker, terminal in [('E2E_PLANNER_RETRY','completed'),('E2E_PLANNER_FAIL','failed')]:
        run_id = create(stack, marker + (' E2E_HOLD' if terminal == 'completed' else '') + ': exercise one bounded isolated planner recovery.')
        if terminal == 'completed':
            wait_for('retried planner accepted and review held', lambda: db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='review'") == '1' and control(stack)['held_review'] > 0)
            saved = json.loads(db_value(stack, f"SELECT json_build_object('key',idempotency_key,'request',request,'response',response)::text FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='plan' ORDER BY created_at LIMIT 1"))
            for _ in range(3):
                req = urllib.request.Request(stack.env['RESEARCH_ACTIVITY_URL'], method='POST', headers={'Authorization':'Bearer '+stack.env['RESEARCH_ACTIVITY_TOKEN'],'Idempotency-Key':saved['key'],'Content-Type':'application/json'}, data=json.dumps(saved['request']).encode())
                with urllib.request.urlopen(req, timeout=15) as response:
                    assert response.status == 200 and json.loads(response.read()) == saved['response']
            assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-planner-retry-1'") == '1'
            assert len([event for event in control(stack)['events'] if event['run_id'] == run_id and event['phase'] == 'plan']) == 2
            control(stack, '/control/release', 'POST')
        final = wait_for(marker, lambda: (state if (state := run_state(stack, run_id))['status'] == terminal else None), seconds=120)
        assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-planner-retry-1' AND status='completed'") == '1'
        assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'
        assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder IN (SELECT id FROM agent_operations WHERE run_id='{run_id}')") == '0'
        attempts = [event for event in control(stack)['events'] if event['run_id'] == run_id and event['phase'] == 'plan']
        assert len(attempts) == 2 and not attempts[0]['has_artifact'] and attempts[1]['planner_retry'], attempts
        audit_count = db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND agent_name='fixture-plan-review'")
        assert audit_count == ('1' if terminal == 'completed' else '0'), 'structurally malformed plan reached scope auditor'
        if terminal == 'completed': assert final.get('artifact_id') and attempts[1]['has_artifact']
        else:
            assert final.get('artifact_id') is None and not attempts[1]['has_artifact']
            assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
        print(f'PASS: {marker} makes one durable retry; terminal {terminal}, no leaked permits or repeated submissions', flush=True)


def scope_audit_cases(stack):
    for marker, terminal, expected_audits in [('E2E_SCOPE_RETRY','completed',2),('E2E_SCOPE_FAIL','failed',2),('E2E_BOUNDS_RETRY','completed',1)]:
        brief = marker + (" E2E_HOLD" if terminal == 'completed' else '') + ': preserve the all-electric baseline and roof-mounted PV; do not substitute gas or ground-mounted PV.'
        run_id = create(stack, brief)
        if terminal == 'completed':
            wait_for('audited plan reaches held reviewer', lambda: db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='review'") == '1' and control(stack)['held_review'] > 0)
            saved = json.loads(db_value(stack, f"SELECT json_build_object('key',idempotency_key,'request',request,'response',response)::text FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='plan' ORDER BY created_at LIMIT 1"))
            for _ in range(3):
                req = urllib.request.Request(stack.env['RESEARCH_ACTIVITY_URL'], method='POST', headers={'Authorization':'Bearer '+stack.env['RESEARCH_ACTIVITY_TOKEN'],'Idempotency-Key':saved['key'],'Content-Type':'application/json'}, data=json.dumps(saved['request']).encode())
                with urllib.request.urlopen(req, timeout=15) as response: assert response.status == 200 and json.loads(response.read()) == saved['response']
            control(stack, '/control/release', 'POST')
        final = wait_for(marker, lambda: (state if (state := run_state(stack, run_id))['status'] == terminal else None), seconds=120)
        assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-planner-retry-1'") == '1'
        assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND agent_name='fixture-plan-review' AND status='completed'") == str(expected_audits)
        events = [event for event in control(stack)['events'] if event['run_id'] == run_id]
        plans = [event for event in events if event['phase'] == 'plan']
        audits = [event for event in events if event['phase'] == 'plan_audit']
        assert len(plans) == 2 and len(audits) == expected_audits and plans[0]['prompt_version'] >= 5, events
        if marker == 'E2E_SCOPE_RETRY':
            assert audits[0]['audit_approved'] is False and audits[1]['audit_approved'] is True
            assert plans[1]['scope_feedback_received'], 'scope feedback did not reach the one durable retry'
        if terminal == 'completed':
            assert final.get('artifact_id') and audits[-1]['audit_approved'] is True
            first_research = next(index for index,event in enumerate(events) if event['phase'] == 'research')
            assert all(index < first_research for index,event in enumerate(events) if event['phase'] == 'plan_audit'), 'investigator started before plan approval'
        else:
            assert final.get('artifact_id') is None and all(not event['audit_approved'] for event in audits)
            assert not any(event['phase'] == 'research' for event in events), 'rejected scope launched an investigator'
        assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'
        assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder IN (SELECT id FROM agent_operations WHERE run_id='{run_id}')") == '0'
        print(f'PASS: {marker}: independent audits={expected_audits}, one bounded planner retry, terminal {terminal}, cached polls add no work', flush=True)
        control(stack, '/control/reset-hold', 'POST')

    run_id = create(stack, 'E2E_SCOPE_QUESTION: ask for an owner baseline before investigating.')
    path = '/runs/' + run_id + '/clarification'
    pending = wait_for('scope auditor question', lambda: request(stack, path)[1])
    plan = json.loads(db_value(stack, f"SELECT response::text FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='plan' ORDER BY created_at LIMIT 1"))
    assert plan['clarification_id'] == pending['id'] and plan['questions'] and not plan.get('work_packets') and not plan['tasks'], plan
    assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-planner-retry-1'") == '0', 'owner choice was replaced by a retry'
    clock = request(stack, '/runs/' + run_id + '/progress')[1]
    assert clock['awaiting_input'] and clock['clock_started'], 'late question lost the existing research clock'
    answer = {'answer':'Preserve the same all-electric baseline and roof-mounted PV footprint.'}
    status, answered = request(stack, path + '/' + pending['id'], 'POST', answer, key=str(uuid.uuid4()))
    assert status == 200 and answered['state']['revision'] == 2
    final = wait_for('answered scope audit', lambda: (state if (state := run_state(stack, run_id))['status'] == 'completed' else None))
    assert final.get('artifact_id') and final['revision'] == 2
    assert request(stack, '/runs/' + run_id + '/progress')[1]['research_started_at'] == clock['research_started_at']
    events = [event for event in control(stack)['events'] if event['run_id'] == run_id]
    assert len([event for event in events if event['phase'] == 'clarify']) == 2
    audits = [event for event in events if event['phase'] == 'plan_audit']
    assert len(audits) == 2 and audits[0]['audit_questions'] == 1 and audits[1]['audit_approved'] is True
    assert all(event['revision'] == 2 for event in events if event['phase'] == 'research')
    print('PASS: late scope question persists without investigators, owner answer reclarifies/replans, existing clock retained, approved report published', flush=True)

    status, schedule = request(stack, '/schedules', 'POST', {'name':'Scope-audit question fixture','brief':'E2E_SCOPE_QUESTION: select an explicit baseline before research.','interval_seconds':3600,'public_brief':True}, key=str(uuid.uuid4()))
    assert status == 201
    status, scheduled = request(stack, '/schedules/' + schedule['id'] + '/run', 'POST', {}, key=str(uuid.uuid4()))
    assert status == 201 and scheduled['state']['request']['noninteractive'] is True
    scheduled_id = scheduled['id']
    failed = wait_for('noninteractive late question fails', lambda: (state if (state := run_state(stack, scheduled_id))['status'] == 'failed' else None))
    assert failed.get('artifact_id') is None
    assert db_value(stack, f"SELECT state||':'||sync_error FROM proactive_schedules WHERE id='{schedule['id']}'") == 'paused:clarification_required'
    assert request(stack, '/runs/' + scheduled_id + '/clarification')[1]['questions']
    assert not any(event['run_id'] == scheduled_id and event['phase'] == 'research' for event in control(stack)['events'])
    assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder IN (SELECT id FROM agent_operations WHERE run_id='{scheduled_id}')") == '0'
    print('PASS: noninteractive audit questions fail visibly and pause the actual admitted public schedule with no investigator or leaked permit', flush=True)


def scope_lifecycle_cases(stack):
    def held_audit(run_id):
        raw = db_value(stack, f"SELECT json_build_object('id',id,'session',session_id,'message',message_id,'task',task_id,'reason',dispatch_reason)::text FROM agent_operations WHERE run_id='{run_id}' AND agent_name='fixture-plan-review' AND status='running' AND task_id IS NOT NULL")
        return json.loads(raw) if raw else None
    run_id = create(stack, 'E2E_AUDIT_AMBIGUOUS E2E_HOLD: preserve a valid owner scope while an accepted audit loses its acknowledgement.')
    audit = wait_for('ambiguous audit identity reconciliation', lambda: held_audit(run_id))
    assert audit['reason'].startswith('uncertain:') and control(stack)['lost_audit_replies'] == 1
    assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder='{audit['id']}'") == '1'
    saved = json.loads(db_value(stack, f"SELECT json_build_object('key',idempotency_key,'request',request)::text FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='plan' ORDER BY created_at LIMIT 1"))
    replies = []
    def replay():
        try:
            req = urllib.request.Request(stack.env['RESEARCH_ACTIVITY_URL'], method='POST', headers={'Authorization':'Bearer '+stack.env['RESEARCH_ACTIVITY_TOKEN'],'Idempotency-Key':saved['key'],'Content-Type':'application/json'}, data=json.dumps(saved['request']).encode())
            with urllib.request.urlopen(req,timeout=30) as response: replies.append((response.status,json.loads(response.read())))
        except Exception as error: replies.append(type(error).__name__)
    thread = threading.Thread(target=replay); thread.start(); time.sleep(1)
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND agent_name='fixture-plan-review'") == '1'
    assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
    control(stack, '/control/audit-release', 'POST')
    thread.join(timeout=20); assert not thread.is_alive() and replies and replies[0][0] == 200, replies
    assert len([event for event in control(stack)['events'] if event['run_id'] == run_id and event['phase'] == 'plan_audit']) == 1
    wait_for('review after resolved audit', lambda: control(stack)['held_review'] > 0)
    control(stack, '/control/release', 'POST')
    final = wait_for('resolved audit publishes', lambda: (state if (state := run_state(stack,run_id))['status'] == 'completed' else None))
    assert final.get('artifact_id')
    current = json.loads(db_value(stack, f"SELECT json_build_object('id',id,'session',session_id,'message',message_id,'task',task_id,'reason',dispatch_reason)::text FROM agent_operations WHERE id='{audit['id']}'"))
    assert current == audit, 'audit durable identity changed during ambiguous reconciliation'
    assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder='{audit['id']}'") == '0'
    print('PASS: accepted audit/lost ACK reconciles same session/message/task; concurrent poll creates no audit or investigator until confirmed approval', flush=True)

    run_id = create(stack, 'E2E_AUDIT_HOLD: cancel while the independent plan audit remains active.')
    audit = wait_for('held audit before cancellation', lambda: held_audit(run_id))
    assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder='{audit['id']}'") == '1'
    assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
    command(stack, run_id, {'type':'cancel'})
    wait_for('held audit confirmed cancelled', lambda: run_state(stack,run_id)['status'] == 'cancelled')
    assert db_value(stack, f"SELECT status FROM agent_operations WHERE id='{audit['id']}'") == 'cancelled'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND agent_name='fixture-plan-review'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM permits WHERE holder='{audit['id']}'") == '0'
    assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
    print('PASS: owner cancellation terminates the held auditor before releasing its permit; no investigator or duplicate audit', flush=True)


def capture_checkpoint(stack, run_id, slice_no, release=True):
    session = wait_for('held incremental session', lambda: db_value(stack, f"SELECT o.session_id FROM agent_operations o JOIN research_packet_operations p ON p.operation_id=o.id WHERE p.run_id='{run_id}' AND p.packet_id='base' AND p.slice={slice_no} AND o.session_id IS NOT NULL AND o.status IN ('submitted','running')") or None)
    wait_for('held checkpoint task', lambda: control(stack).get('held_checkpoint', 0) > 0)
    session = str(uuid.UUID(session))
    import base64
    def b64(data): return base64.urlsafe_b64encode(data).rstrip(b'=').decode()
    now = int(time.time())
    header = b64(json.dumps({'alg':'RS256','kid':'local-fixture','typ':'JWT'},separators=(',',':')).encode())
    claims = {'iss':stack.env['RETRIEVAL_JWT_ISSUER'],'aud':stack.env['RETRIEVAL_JWT_AUDIENCE'],'sub':f'actor/local-fixture/session-{session}','iat':now,'nbf':now-1,'exp':now+600,'actor.ate.dev':{'atespace':'local-fixture','actorName':f'session-{session}','actorUID':'fixture-actor-'+session}}
    signing = (header+'.'+b64(json.dumps(claims,separators=(',',':')).encode())).encode()
    signature = subprocess.run(['openssl','dgst','-sha256','-sign',str(stack.work/'oidc.key')],input=signing,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True).stdout
    token = signing.decode()+'.'+b64(signature)
    def mcp(payload, mcp_session=None):
        headers = {'Authorization':'Bearer '+token,'Content-Type':'application/json'}
        if mcp_session: headers['Mcp-Session-Id'] = mcp_session
        req = urllib.request.Request(f'http://127.0.0.1:{stack.ports["research"]}/mcp', data=json.dumps(payload).encode(), headers=headers, method='POST')
        with urllib.request.urlopen(req, timeout=15) as result:
            return json.loads(result.read()), result.headers.get('mcp-session-id')
    _, mcp_session = mcp({'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
    assert mcp_session
    result, _ = mcp({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'read_document','arguments':{'document_id':'fixture'}}}, mcp_session)
    assert result['result']['isError'] is False, result
    checkpoint_id = str(uuid.uuid4())
    result, _ = mcp({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'research_checkpoint','arguments':{'checkpoint_id':checkpoint_id,'claims':[{'id':'c1','statement':'Fixture fact','supports':[{'passage_id':'pass_'+'1'*64,'quote':'Fixture fact'}]}]}}}, mcp_session)
    assert result['result']['isError'] is False, result
    assert db_value(stack, f"SELECT count(*) FROM research_checkpoints WHERE id='{checkpoint_id}'") == '1'
    if release: control(stack, '/control/checkpoint-release', 'POST')
    return checkpoint_id


def planner_normalization_case(stack):
    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_PLAN_NORMALIZE: explain the fixture evidence.',
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    run_id = str(uuid.UUID(body['id']))
    final = wait_for('normalized planner publication', lambda: (s if (s := run_state(stack, run_id))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    assert final.get('artifact_id'), final
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='plan' AND response->'normalizations' ? 'packet_label_from_id' AND response->'normalizations' ? 'redundant_closing_brace' AND response->'work_packets'->0->>'task'='work 1'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND step_key LIKE '%-planner-retry-1'") == '0'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'
    events = [e for e in control(stack)['events'] if e['run_id'] == run_id]
    assert sum(e['phase']=='plan' for e in events) == 1, events
    assert any(e['phase']=='research' for e in events), events


def incremental_deadline_case(stack):
    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_SLICE_DEADLINE: retain a sourced fixture checkpoint.',
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    run_id = str(uuid.UUID(body['id']))
    checkpoint_id = capture_checkpoint(stack, run_id, 0, release=False)
    # Advance only this isolated fixture row's clock; the mocked remote task remains held.
    db_value(stack, f"UPDATE agent_operations SET started_at=now()-interval '601 seconds' WHERE id=(SELECT operation_id FROM research_checkpoints WHERE id='{checkpoint_id}')")
    final = wait_for('confirmed slice-deadline publication', lambda: (s if (s := run_state(stack, run_id))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    status, artifact = request(stack, '/artifacts/' + final['artifact_id'])
    assert status == 200 and artifact['partial'] is True and artifact['gaps'], (status, artifact)
    assert db_value(stack, f"SELECT count(*) FROM research_snapshots WHERE run_id='{run_id}' AND content->'checkpoints' ? '{checkpoint_id}'") != '0'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE id=(SELECT operation_id FROM research_checkpoints WHERE id='{checkpoint_id}') AND status='cancelled'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'


def incremental_case(stack):
    original = 'E2E_CLARIFY_OBJECT_RETRY: compare the fixture choices without guessing the owner preference.'
    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':original,
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    clarified = body['id']
    path = '/runs/' + clarified + '/clarification'
    pending = wait_for('corrected clarification', lambda: request(stack, path)[1])
    assert pending['revision'] == 1 and pending['questions'] == ['Which fixture scope should stay constant?'], pending
    events = [e for e in control(stack)['events'] if e['run_id'] == clarified and e['phase'] == 'clarify']
    assert len(events) == 2 and not events[0]['planner_retry'] and events[1]['planner_retry'], events
    assert not events[1]['has_candidate_plan'] and 'packet' not in events[1]['retry_instruction'].lower(), events[1]
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{clarified}' AND step_key LIKE '%-planner-retry-1' AND status='completed'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{clarified}' AND request->>'phase'='plan'") == '0'
    answer = 'Keep fixture scope A.'
    status, result = request(stack, path + '/' + pending['id'], 'POST', {'answer':answer}, key=str(uuid.uuid4()))
    assert status == 200 and result['state']['revision'] == 2, (status, result)
    final = wait_for('corrected clarification publication', lambda: (s if (s := run_state(stack, clarified))['status'] in ('completed','failed') else None))
    assert final['status'] == 'completed' and final['instructions'] == [original, answer], final
    assert db_value(stack, f"SELECT count(*) FROM research_clarifications WHERE run_id='{clarified}' AND revision=1 AND answered_at IS NOT NULL AND answer='Keep fixture scope A.'") == '1'
    events = [e for e in control(stack)['events'] if e['run_id'] == clarified and e['revision'] == 2]
    assert not any(e['phase'] == 'clarify' for e in events), events
    assert any(e['phase'] == 'plan' and e['owner_clarifications'] == 1 for e in events), events
    print('PASS: malformed clarification gets one phase-specific correction, owner answer persists and original brief reaches planning', flush=True)

    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_INCREMENTAL: explain the narrow fixture question.',
        'profile':{'fanout':2,'budget_seconds':300,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    run_id = body['id']
    final = wait_for('incremental publication', lambda: (s if (s := run_state(stack, run_id))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    assert final.get('artifact_id'), final
    assert db_value(stack, f"SELECT count(*) FROM research_snapshot_seals s JOIN research_artifacts a ON a.run_id=s.run_id AND a.kind='report' AND a.content->>'snapshot_id'=s.snapshot_id::text WHERE s.run_id='{run_id}'") == '1'
    status, artifact = request(stack, '/artifacts/' + final['artifact_id'])
    assert status == 200 and artifact['partial'] is True and 'Requirement core_question: unanswered' in artifact['gaps'], (status, artifact)
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{run_id}' AND request->>'phase'='review' AND response->'coverage'->0->>'status'='unanswered' AND response->'coverage'->0->'evidence_claim_ids'='[]'::jsonb") != '0'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'

    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_TYPED_REVIEW: resolve a missing fixture comparison.',
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':2}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    review_run = str(uuid.UUID(body['id']))
    final = wait_for('typed review convergence', lambda: (s if (s := run_state(stack, review_run))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{review_run}' AND request->>'phase'='review' AND response->>'review_action'='investigate'") == '1'
    assert int(db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{review_run}' AND request->>'phase'='review' AND response->>'review_action'='accept'")) >= 1
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{review_run}' AND request->>'phase'='plan' AND request->>'cycle'='2' AND request->>'review_action'='investigate'") == '1'
    events = [e for e in control(stack)['events'] if e['run_id'] == review_run and e['phase'] == 'plan']
    expected_issue = {'id':'missing-comparison','kind':'missing_core_answer','severity':'blocking','target':'core_question','description':'The comparison lacks evidence.','repair':'Investigate the comparison.','acceptance':'The comparison has a source.'}
    assert any(e['review_action'] == 'investigate' and e['review_issues'] == [expected_issue] for e in events), events

    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_TYPED_EDIT: clarify an existing fixture finding.',
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':2}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    edit_run = str(uuid.UUID(body['id']))
    final = wait_for('typed edit convergence', lambda: (s if (s := run_state(stack, edit_run))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    events = [e for e in control(stack)['events'] if e['run_id'] == edit_run]
    expected_issue = {'id':'clarify-finding','kind':'unsupported_claim','severity':'blocking','target':'core_question','description':'The statement needs context.','repair':'Clarify the fixture finding.','acceptance':'The statement includes context.'}
    assert any(e['phase']=='plan' and e['review_action']=='edit' and e['review_issues']==[expected_issue] for e in events), events
    assert sum(e['phase']=='research' for e in events) == 1, events
    assert sum(e['phase']=='edit' for e in events) == 1, events
    assert db_value(stack, f"SELECT count(*) FROM research_phase_receipts WHERE run_id='{edit_run}' AND request->>'phase'='assemble' AND request->>'cycle'='2' AND response IS NOT NULL") == '1'

    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_REVIEW_REPAIR: review the fixture evidence.',
        'profile':{'fanout':1,'budget_seconds':300,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    repair_run = str(uuid.UUID(body['id']))
    final = wait_for('bounded review correction', lambda: (s if (s := run_state(stack, repair_run))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{repair_run}' AND step_key LIKE '%-review-format-retry'") == '1'
    reviews = [e for e in control(stack)['events'] if e['run_id']==repair_run and e['phase']=='review']
    repaired = [i for i,e in enumerate(reviews) if e['review_repair']]
    assert len(repaired)==1 and repaired[0]>0 and reviews[repaired[0]-1]['review_binding_hash']==reviews[repaired[0]]['review_binding_hash'], reviews
    events = [e for e in control(stack)['events'] if e['run_id'] == run_id]
    assert any(e['phase'] == 'research' and e['agent'] == 'fixture-incremental-research' for e in events), events
    assert not any(e['phase'] == 'plan_audit' for e in events), events

    # The actor JWT is signed only with the private key of this isolated stack.
    # Unlike DB-seeded fixtures, this sends the passage and checkpoint through the
    # real authenticated MCP gateway before allowing the first slice to finish.
    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_CHECKPOINT_DAG: compare the fixture evidence.',
        'profile':{'fanout':2,'budget_seconds':300,'review_cycles':2}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    run_id = str(uuid.UUID(body['id']))
    checkpoint_id = capture_checkpoint(stack, run_id, 0)
    second_checkpoint_id = capture_checkpoint(stack, run_id, 1)
    final = wait_for('checkpoint incremental publication', lambda: (s if (s := run_state(stack, run_id))['status'] in ('completed','failed') else None), seconds=180)
    assert final['status'] == 'completed', final
    assert db_value(stack, f"SELECT count(*) FROM research_snapshots WHERE run_id='{run_id}' AND content->'checkpoints' ? '{checkpoint_id}' AND content->'checkpoints' ? '{second_checkpoint_id}'") != '0'
    events = [e for e in control(stack)['events'] if e['run_id'] == run_id]
    assert any(e['phase']=='research' and e['packet_id']=='dependent' for e in events), events
    assert sum(e['phase']=='review' for e in events) >= 2, events

    status, body = request(stack, '/runs', 'POST', {
        'kind':'research', 'brief':'E2E_FALLBACK: retain a partial fixture answer.',
        'profile':{'fanout':1,'budget_seconds':60,'review_cycles':1}, 'incremental':True,
    }, key=str(uuid.uuid4()))
    assert status == 201, (status, body)
    run_id = str(uuid.UUID(body['id']))
    checkpoint_id = capture_checkpoint(stack, run_id, 0)
    final = wait_for('approved partial fallback', lambda: (s if (s := run_state(stack, run_id))['status'] in ('completed','failed') else None), seconds=90)
    assert final['status'] == 'completed', final
    status, artifact = request(stack, '/artifacts/' + final['artifact_id'])
    assert status == 200 and artifact['partial'] is True and artifact['gaps'], (status, artifact)
    assert db_value(stack, f"SELECT count(*) FROM research_snapshot_seals s JOIN research_artifacts a ON a.run_id=s.run_id AND a.kind='report' AND a.content->>'snapshot_id'=s.snapshot_id::text WHERE s.run_id='{run_id}'") == '1'
    assert db_value(stack, f"SELECT count(*) FROM agent_operations WHERE run_id='{run_id}' AND status NOT IN ('completed','cancelled','failed')") == '0'


def run(stack):
    scoped_cases(stack)
    # An offline dispatcher must leave the request durable and queued.
    stack.stop('dispatcher')
    id = create(stack, 'E2E_HOLD: test source attribution and revisions')
    time.sleep(1)
    assert run_state(stack, id)['status'] == 'queued'
    assert db_count(stack, id, 'outbox', "operation='start' AND delivered_at IS NULL") == 1
    stack.start_dispatcher()
    # Exercise live SSE authentication and cursor resume across new run events.
    wait_for('review waiting in fake Kagent', lambda: control(stack)['held_review'] > 0)
    event_req = urllib.request.Request(stack.api + f'/api/agent-platform/v1/runs/{id}/events', headers={'Authorization': 'Bearer ' + stack.env['BRIDGE_TOKEN'], 'X-Agent-Owner': stack.env['OWNER_SUBJECT']})
    with urllib.request.urlopen(event_req, timeout=15) as stream:
        first = None
        for _ in range(20):
            line = stream.readline().decode().strip()
            if line.startswith('id:'): first = int(line[3:].strip()); break
        assert first is not None, 'SSE did not emit an event ID'
    command(stack, id, {'type': 'instruct', 'text': 'Correct the brief: include uncertainty.'})
    event_req.add_header('Last-Event-ID', str(first))
    with urllib.request.urlopen(event_req, timeout=15) as stream:
        second = None
        for _ in range(40):
            line = stream.readline().decode().strip()
            if line.startswith('id:'): second = int(line[3:].strip()); break
        assert second is not None and second > first, (first, second)
    # Replay durable workflow state after worker restart, then unblock the old review.
    stack.stop('dispatcher')
    stack.restart_worker()
    stack.start_dispatcher()
    control(stack, '/control/release', 'POST')
    final = wait_for('revised research completion', lambda: (s if (s := run_state(stack, id))['status'] == 'completed' else None))
    assert final['revision'] == 2 and final.get('artifact_id'), final
    assert db_count(stack, id, 'run_events', "kind='started'") == 1
    status, reports = request(stack, f'/runs/{id}/artifacts')
    assert status == 200
    published = [a for a in reports if a['kind'] in ('report', 'published')]
    assert published and all(a['revision'] == 2 for a in published), reports
    status, artifact = request(stack, '/artifacts/' + final['artifact_id'])
    assert status == 200 and artifact['revision'] == 2 and artifact['test_only'] is True, artifact
    assert 'Fixture finding' in json.dumps(artifact['content']), artifact
    assert re.fullmatch(r'[0-9a-f]{64}', artifact['digest']), artifact
    assert any(a['id'] == artifact['id'] and a['digest'] == artifact['digest'] and a['revision'] == final['revision'] for a in reports), reports
    status, _ = request(stack, '/artifacts/' + artifact['id'], headers={'X-Agent-Owner': 'wrong-owner'})
    assert status == 401, status
    status, _ = request(stack, '/artifacts/' + str(uuid.uuid4()))
    assert status == 404, status
    status, _ = request(stack, '/runs', 'POST', {'kind': 'public_monitor', 'brief': 'unsupported'}, key=str(uuid.uuid4()))
    assert status == 422, status
    print('PASS: durable dispatcher restart, SSE resume, stale-review rejection, worker restart, and test report', flush=True)

    cancel_id = create(stack, 'E2E_CANCEL: exercise cancellation of a pending remote task')
    wait_for('pending remote task', lambda: control(stack)['held_cancel'] > 0)
    command(stack, cancel_id, {'type': 'cancel'})
    cancelled = wait_for('confirmed cancellation', lambda: (s if (s := run_state(stack, cancel_id))['status'] == 'cancelled' else None))
    assert cancelled.get('artifact_id') is None, cancelled
    assert control(stack)['cancelled'] > 0, 'remote cancellation was not confirmed'
    print('PASS: remote task cancellation and terminal run state', flush=True)
    control(stack, '/control/reset-hold', 'POST')
    planner_retry_cases(stack)
    control(stack, '/control/reset-hold', 'POST')
    scope_audit_cases(stack)
    scope_lifecycle_cases(stack)
