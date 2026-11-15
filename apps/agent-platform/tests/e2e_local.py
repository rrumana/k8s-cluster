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


def create(stack, brief):
    status, body = request(stack, '/runs', 'POST', {'kind': 'research', 'brief': brief, 'profile': {'fanout': 2, 'budget_seconds': 300, 'review_cycles': 2}}, key=str(uuid.uuid4()))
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


def run(stack):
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
