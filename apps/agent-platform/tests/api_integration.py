"""Exercise the real API against an isolated PostgreSQL database; no cluster access."""
import concurrent.futures
import json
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
