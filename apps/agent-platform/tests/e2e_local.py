"""Black-box local workflow integration; driven by scripts/ai/agent-platform/dev/run.sh."""
import json
import re
import subprocess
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
        if terminal == 'completed': assert final.get('artifact_id') and attempts[1]['has_artifact']
        else:
            assert final.get('artifact_id') is None and not attempts[1]['has_artifact']
            assert not any(event['run_id'] == run_id and event['phase'] == 'research' for event in control(stack)['events'])
        print(f'PASS: {marker} makes one durable retry; terminal {terminal}, no leaked permits or repeated submissions', flush=True)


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
