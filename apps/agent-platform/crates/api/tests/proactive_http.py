#!/usr/bin/env python3
"""API-only fixture: requires a disposable migrated TEST_DATABASE_URL."""
import concurrent.futures
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

TOKEN = 'proactive-local-test-token-not-production'
OWNER = 'proactive-test-owner'
API = '/api/agent-platform/v1'
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(base, method, path, body=None, key=None, owner=OWNER, token=TOKEN):
    headers = {'Authorization': 'Bearer ' + token, 'X-Agent-Owner': owner}
    if key is not None:
        headers['Idempotency-Key'] = key
    if body is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(base + API + path, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
    try:
        with opener.open(request, timeout=10) as response:
            data = response.read()
            return response.status, json.loads(data) if data else None
    except urllib.error.HTTPError as error:
        return error.code, None


def launch(binary, enabled):
    with socket.socket() as socket_:
        socket_.bind(('127.0.0.1', 0))
        port = socket_.getsockname()[1]
    env = dict(os.environ, DATABASE_URL=os.environ['TEST_DATABASE_URL'], BRIDGE_TOKEN=TOKEN,
               OWNER_SUBJECT=OWNER, LISTEN_ADDRESS=f'127.0.0.1:{port}', RESEARCH_MODE='synthetic',
               PROACTIVE_TEST_MODE='true' if enabled else 'false', PROACTIVE_READ_ONLY_QUALIFIED='false')
    log = tempfile.TemporaryFile()
    process = subprocess.Popen([str(binary)], env=env, stdout=log, stderr=log)
    base = f'http://127.0.0.1:{port}'
    for _ in range(100):
        if process.poll() is not None:
            raise AssertionError('API exited during fixture startup')
        try:
            with opener.open(base + '/readyz', timeout=1) as response:
                if response.status == 204:
                    return process, log, base
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(.05)
    raise AssertionError('API fixture did not become ready')


def stop(process, log):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    log.close()


def main():
    binary = pathlib.Path(sys.argv[1]).resolve()
    subprocess.run([str(binary), 'migrate'], env=dict(os.environ, DATABASE_URL=os.environ['TEST_DATABASE_URL']), check=True)
    process, log, base = launch(binary, True)
    disabled = None
    try:
        assert call(base, 'GET', '/capabilities', owner='wrong-owner')[0] == 401
        assert call(base, 'GET', '/schedules', token='wrong-token')[0] == 401
        assert call(base, 'GET', '/capabilities')[1] == {'research_mode': 'synthetic', 'schedules_enabled': True, 'discord_enabled': False}
        body = {'name': 'Public release brief', 'brief': 'Compare only public release notes', 'interval_seconds': 900, 'public_brief': True}
        create_key = str(uuid.uuid4())
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
            results = list(executor.map(lambda _: call(base, 'POST', '/schedules', body, create_key), range(24)))
        assert sum(status == 201 for status, _ in results) == 1
        assert all(status in (200, 201) for status, _ in results)
        ids = {record['id'] for _, record in results}
        assert len(ids) == 1
        schedule_id = ids.pop()
        assert call(base, 'POST', '/schedules', dict(body, brief='different payload'), create_key)[0] == 409
        assert call(base, 'POST', '/schedules', dict(body, public_brief=False), str(uuid.uuid4()))[0] == 422
        paused = call(base, 'POST', f'/schedules/{schedule_id}/pause', key='pause-once')
        assert paused[0] == 200 and paused[1]['state'] == 'paused'
        assert call(base, 'POST', f'/schedules/{schedule_id}/run', key='blocked-while-paused')[0] == 409
        assert call(base, 'POST', f'/schedules/{schedule_id}/resume', key='resume-once')[1]['state'] == 'active'
        assert call(base, 'POST', f'/schedules/{schedule_id}/pause', key='pause-once') == paused
        assert call(base, 'GET', '/schedules')[1][0]['state'] == 'active'
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
            runs = list(executor.map(lambda _: call(base, 'POST', f'/schedules/{schedule_id}/run', key='one-manual-occurrence'), range(24)))
        assert sum(status == 201 for status, _ in runs) == 1
        assert all(status in (200, 201) for status, _ in runs)
        run_ids = {record['id'] for _, record in runs}
        assert len(run_ids) == 1
        run_id = str(uuid.UUID(run_ids.pop()))
        assert call(base, 'POST', f'/schedules/{schedule_id}/run', key='overlap')[0] == 409
        disabled = launch(binary, False)
        assert call(disabled[2], 'GET', '/capabilities')[1]['schedules_enabled'] is False
        assert call(disabled[2], 'POST', '/schedules', body, str(uuid.uuid4()))[0] == 422
        assert call(disabled[2], 'POST', f'/schedules/{schedule_id}/run', key='gated')[0] == 422
        # Lifecycle stop remains available while new proactive work is disabled.
        assert call(disabled[2], 'POST', f'/schedules/{schedule_id}/pause', key='safe-stop')[0] == 200
        assert call(disabled[2], 'DELETE', f'/schedules/{schedule_id}', key='safe-delete')[0] == 204
        assert call(base, 'POST', f'/schedules/{schedule_id}/resume', key='cannot-restore-delete')[0] == 409
        assert call(base, 'POST', f'/schedules/{schedule_id}/run', key='cannot-run-delete')[0] == 409
        assert call(base, 'GET', '/schedules')[1] == []
        # A lost successful manual response can still retrieve its original run.
        assert call(base, 'POST', f'/schedules/{schedule_id}/run', key='one-manual-occurrence')[1]['id'] == run_id
        # Seed an inbox fixture; the production projector's exact-report binding
        # and concurrent uniqueness are exercised by the Rust durability tests.
        sql = f"INSERT INTO proactive_inbox(id,owner,schedule_id,run_id,title,status,test_only) VALUES('{run_id}','{OWNER}','{schedule_id}','{run_id}','Fixture result','failed',true)"
        subprocess.run(['psql', os.environ['TEST_DATABASE_URL'], '-v', 'ON_ERROR_STOP=1', '-c', sql], check=True, stdout=subprocess.DEVNULL)
        inbox = call(base, 'GET', '/inbox')[1]
        assert len(inbox) == 1 and inbox[0]['run_id'] == run_id and inbox[0]['read_at'] is None
        assert call(base, 'POST', f'/inbox/{run_id}/read', key='read-once')[0] == 204
        assert call(base, 'GET', '/inbox')[1][0]['read_at'] is not None
        assert call(base, 'POST', f'/inbox/{run_id}/dismiss', key='dismiss-once')[0] == 204
        assert call(base, 'POST', f'/inbox/{run_id}/dismiss', key='dismiss-once')[0] == 204
        assert call(base, 'GET', '/inbox')[1] == []
        print('proactive API auth, concurrent idempotency, pause/resume/delete, gates and inbox read/dismiss passed')
    finally:
        if disabled:
            stop(disabled[0], disabled[1])
        stop(process, log)


if __name__ == '__main__':
    main()
