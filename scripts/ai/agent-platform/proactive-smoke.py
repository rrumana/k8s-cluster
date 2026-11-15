#!/usr/bin/env python3
"""Run one owner-authorized public-research schedule and leave no active schedule.

Uses the existing preview smoke's protected Secret read and loopback port-forward.
Uses the official Temporal CLI over hostname-verified mTLS to trigger the created
Schedule exactly once, then checks its Tick workflow result against the API run.
Creates a retained run/report, reads/dismisses its inbox item, and deletes the
schedule from PostgreSQL and Temporal in finally. This checks orchestration,
not independent research quality. Run under the pinned dev Nix shell for the CLI.
"""
import argparse
import base64
import json
import os
import importlib.util
import pathlib
import socket
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

sys.dont_write_bytecode = True
module_spec = importlib.util.spec_from_file_location('preview_smoke_helpers', pathlib.Path(__file__).with_name('preview-smoke.py'))
helpers = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(helpers)
API = helpers.API


def decoded_payload(payload):
    metadata = payload.get('metadata', {})
    if base64.b64decode(metadata.get('encoding', ''), validate=True) != b'json/plain':
        raise RuntimeError('Temporal payload used an unsupported encoding')
    return json.loads(base64.b64decode(payload['data'], validate=True))


def workflow_result(history, schedule_id):
    events = history.get('events', [])
    started = next((event['workflowExecutionStartedEventAttributes'] for event in events
                    if 'workflowExecutionStartedEventAttributes' in event), None)
    if not started or started.get('workflowType', {}).get('name') != 'ProactiveTickWorkflow':
        raise RuntimeError('Temporal execution was not the expected tick workflow')
    inputs = started.get('input', {}).get('payloads', [])
    if len(inputs) != 1 or decoded_payload(inputs[0]) != schedule_id:
        raise RuntimeError('Temporal tick input did not match the created schedule')
    completed = next((event['workflowExecutionCompletedEventAttributes'] for event in events
                      if 'workflowExecutionCompletedEventAttributes' in event), None)
    if completed is None:
        if any(name in event for event in events for name in ('workflowExecutionFailedEventAttributes',
                   'workflowExecutionCanceledEventAttributes', 'workflowExecutionTerminatedEventAttributes',
                   'workflowExecutionTimedOutEventAttributes')):
            raise RuntimeError('Temporal tick terminated without a successful admission')
        return None
    payloads = completed.get('result', {}).get('payloads', [])
    if len(payloads) != 1:
        raise RuntimeError('Temporal tick returned no unique run ID')
    return str(uuid.UUID(decoded_payload(payloads[0])))


class TemporalClient:
    def __init__(self, args):
        self.args = args
        self.executable = args.temporal_cli or os.environ.get('TEMPORAL_CLI') or shutil.which('temporal')
        if not self.executable or not os.path.isfile(self.executable) or not os.access(self.executable, os.X_OK):
            raise RuntimeError('official Temporal CLI required: run this script under scripts/ai/agent-platform/dev/shell.nix')
        self.directory = None
        self.forward = None
        self.command = None
        self.trigger_attempted = False

    def open(self):
        self.directory = tempfile.TemporaryDirectory(prefix='agent-platform-temporal-smoke-')
        try:
            raw = subprocess.check_output(['kubectl', '-n', self.args.namespace, 'get', 'secret',
                       self.args.temporal_tls_secret, '-o', 'json'], stderr=subprocess.DEVNULL, timeout=15)
            secret = json.loads(raw)['data']
            for name in ('ca.crt', 'tls.crt', 'tls.key'):
                value = base64.b64decode(secret[name], validate=True)
                if not value or len(value) > 131072:
                    raise ValueError('invalid certificate size')
                path = pathlib.Path(self.directory.name) / name
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, 'wb') as output:
                    output.write(value)
        except (subprocess.SubprocessError, KeyError, ValueError, OSError):
            raise RuntimeError('could not prepare protected Temporal mTLS credential files') from None
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        self.forward = subprocess.Popen(['kubectl', '-n', self.args.temporal_kube_namespace,
                          'port-forward', '--address', '127.0.0.1', 'service/' + self.args.temporal_service,
                          f'{port}:7233'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ready_deadline = time.monotonic() + 15
        while time.monotonic() < ready_deadline:
            if self.forward.poll() is not None:
                raise RuntimeError('Temporal port-forward exited before becoming ready')
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', port)) == 0:
                    break
            time.sleep(.1)
        else:
            raise RuntimeError('Temporal port-forward did not become ready')
        root = pathlib.Path(self.directory.name)
        self.command = [self.executable, '--disable-config-env', '--disable-config-file',
                        '--address', f'127.0.0.1:{port}', '--namespace', self.args.temporal_namespace,
                        # CLI 1.9.1's command discovery misparses a bare --tls
                        # before the subcommand; use its explicit boolean form.
                        '--tls=true', '--tls-server-name', self.args.temporal_server_name,
                        '--tls-ca-path', str(root / 'ca.crt'), '--tls-cert-path', str(root / 'tls.crt'),
                        '--tls-key-path', str(root / 'tls.key'), '--command-timeout', '15s',
                        '--client-connect-timeout', '10s', '--output', 'json',
                        '--no-json-shorthand-payloads', '--log-level', 'never', '--color', 'never']

    def invoke(self, arguments, mutating=False, missing_ok=False):
        try:
            result = subprocess.run(self.command + arguments, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=20, check=False)
        except (subprocess.SubprocessError, OSError):
            if mutating:
                raise RuntimeError('Temporal mutation outcome is uncertain; command will not be retried') from None
            raise RuntimeError('Temporal observation failed') from None
        if result.returncode:
            # Exact pinned-CLI response confirmed with a disposable local server.
            # TLS, auth, namespace, and connectivity errors are never absence.
            if missing_ok and result.stderr.strip().lower() == b'error: schedule not found':
                return None
            if result.stderr.startswith(b'Error: unknown flag:'):
                raise RuntimeError('Temporal CLI rejected an unsupported command option')
            if mutating:
                raise RuntimeError('Temporal mutation failed or is uncertain; command will not be retried')
            raise RuntimeError('Temporal observation failed')
        if mutating:
            return None
        if len(result.stdout) > 4194304:
            raise RuntimeError('Temporal observation exceeded the response limit')
        try:
            return json.loads(result.stdout)
        except (ValueError, UnicodeError):
            raise RuntimeError('Temporal CLI returned an invalid observation') from None

    def describe(self, schedule_id, missing_ok=False):
        return self.invoke(['schedule', 'describe', '--schedule-id', 'agent-proactive-' + schedule_id], missing_ok=missing_ok)

    def trigger(self, schedule_id):
        if self.trigger_attempted:
            raise RuntimeError('a second Temporal trigger is forbidden in this smoke test')
        self.trigger_attempted = True
        self.invoke(['schedule', 'trigger', '--schedule-id', 'agent-proactive-' + schedule_id,
                     '--overlap-policy', 'Skip'], mutating=True)

    def history(self, workflow_id, run_id):
        return self.invoke(['workflow', 'show', '--workflow-id', workflow_id, '--run-id', run_id])

    def deleted(self, schedule_id):
        return self.describe(schedule_id, missing_ok=True) is None

    def delete(self, schedule_id):
        self.invoke(['schedule', 'delete', '--schedule-id', 'agent-proactive-' + schedule_id], mutating=True)

    def close(self):
        if self.forward is not None:
            self.forward.terminate()
            try:
                self.forward.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.forward.kill()
                self.forward.wait()
        if self.directory is not None:
            self.directory.cleanup()


def validate_schedule(description, schedule_id, queue):
    action = description.get('schedule', {}).get('action', {}).get('startWorkflow', {})
    if action.get('workflowType', {}).get('name') != 'ProactiveTickWorkflow' or action.get('taskQueue', {}).get('name') != queue:
        raise RuntimeError('Temporal schedule action did not match the proactive worker')
    if action.get('workflowId') != 'proactive-tick-' + schedule_id:
        raise RuntimeError('Temporal schedule had an unexpected workflow-ID prefix')
    payloads = action.get('input', {}).get('payloads', [])
    if len(payloads) != 1 or decoded_payload(payloads[0]) != schedule_id:
        raise RuntimeError('Temporal schedule action did not bind the created schedule ID')


def tick_execution(description, schedule_id):
    info = description.get('info', {})
    if int(info.get('actionCount', '0')) != 1:
        raise RuntimeError('Temporal schedule did not report exactly one trigger action')
    recent = info.get('recentActions', [])
    if len(recent) != 1:
        raise RuntimeError('Temporal schedule did not report one unique tick execution')
    execution = recent[0].get('startWorkflowResult', {})
    workflow_id = execution.get('workflowId', '')
    if not workflow_id.startswith('proactive-tick-' + schedule_id + '-'):
        raise RuntimeError('Temporal execution was not created by this schedule')
    return workflow_id, str(uuid.UUID(execution['runId']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--namespace', default='agent-platform')
    parser.add_argument('--service', default='agent-platform-api')
    parser.add_argument('--secret', default='agent-platform-api')
    parser.add_argument('--secret-key', default='BRIDGE_TOKEN')
    parser.add_argument('--owner', default=helpers.OWNER)
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--temporal-cli', help='Path to the official pinned Temporal CLI')
    parser.add_argument('--temporal-kube-namespace', default='temporal')
    parser.add_argument('--temporal-service', default='temporal-frontend')
    parser.add_argument('--temporal-namespace', default='agent-platform')
    parser.add_argument('--temporal-tls-secret', default='temporal-client-tls')
    parser.add_argument('--temporal-server-name', default='temporal-frontend.temporal.svc.cluster.local')
    parser.add_argument('--proactive-task-queue', default='agent-proactive')
    args = parser.parse_args()
    if not 1 <= args.timeout <= 600:
        raise RuntimeError('timeout must be between 1 and 600 seconds, below the 900-second recurrence')
    token = helpers.secret(args.namespace, args.secret, args.secret_key)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(['kubectl', '-n', args.namespace, 'port-forward', '--address', '127.0.0.1',
                                'service/' + args.service, f'{port}:8080'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), helpers.NoRedirect())
    base = f'http://127.0.0.1:{port}'
    schedule_id = None
    temporal = None
    creation_attempted = False
    name = 'Proactive smoke ' + str(uuid.uuid4())
    cleanup_key = str(uuid.uuid4())
    create_key = str(uuid.uuid4())
    deadline = time.monotonic() + args.timeout

    def request(method, path, payload=None, key=None):
        return helpers.request(opener, base, method, API + path, token, args.owner, payload, key)

    def mutation(method, path, payload=None, key=None):
        # An ambiguous response reuses the immutable key and payload.
        for attempt in range(2):
            try:
                return request(method, path, payload, key)
            except RuntimeError:
                if attempt:
                    raise
                time.sleep(.2)

    def schedules():
        status, records = request('GET', '/schedules')
        helpers.expect(status, {200}, 'schedule listing')
        return records

    def await_state(wanted):
        while time.monotonic() < deadline:
            record = next((item for item in schedules() if item.get('id') == schedule_id), None)
            if record and record.get('state') == wanted and record.get('sync_state') == 'synced':
                return
            time.sleep(1)
        raise RuntimeError('schedule did not reach synchronized ' + wanted + ' state')

    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError('API port-forward exited')
            try:
                status, _ = helpers.request(opener, base, 'GET', '/readyz')
                if status == 204:
                    break
            except RuntimeError:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('API did not become ready')
        status, capabilities = request('GET', '/capabilities')
        helpers.expect(status, {200}, 'capabilities')
        mode = capabilities.get('research_mode')
        if mode not in ('synthetic', 'unverified') or capabilities.get('schedules_enabled') is not True:
            raise RuntimeError('public-research scheduling is not explicitly enabled in a supported mode')
        temporal = TemporalClient(args)
        temporal.open()
        body = {
            'name': name,
            'public_brief': True,
            'brief': ('Using only official Temporal documentation at https://docs.temporal.io/, explain durable execution '
                      'and recovery in three concise bullets with exact supporting source URLs. Perform one short public '
                      'read-only research task. Do not modify clusters/accounts or send messages. This is an orchestration '
                      'smoke test, not independently verified research.'),
            'interval_seconds': 900,
            'profile': {'fanout': 1, 'budget_seconds': 600, 'review_cycles': 2},
        }
        creation_attempted = True
        status, record = mutation('POST', '/schedules', body, create_key)
        helpers.expect(status, {200, 201}, 'schedule creation')
        schedule_id = str(uuid.UUID(record['id']))
        print(f'schedule {schedule_id}: created; research mode {mode}', flush=True)
        # Stop recurrence immediately, then verify both lifecycle directions.
        status, _ = mutation('POST', f'/schedules/{schedule_id}/pause', key=str(uuid.uuid4()))
        helpers.expect(status, {200}, 'initial pause')
        await_state('paused')
        status, _ = mutation('POST', f'/schedules/{schedule_id}/resume', key=str(uuid.uuid4()))
        helpers.expect(status, {200}, 'resume')
        await_state('active')
        description = temporal.describe(schedule_id)
        validate_schedule(description, schedule_id, args.proactive_task_queue)
        if int(description.get('info', {}).get('actionCount', '0')) != 0:
            raise RuntimeError('new schedule already had an action; refusing another trigger')
        current = next(item for item in schedules() if item.get('id') == schedule_id)
        if current.get('last_run_id') is not None:
            raise RuntimeError('new schedule already admitted work; refusing another trigger')
        temporal.trigger(schedule_id)  # Exactly one CLI mutation; never retry ambiguity.
        run_id = None
        while time.monotonic() < deadline:
            current = next((item for item in schedules() if item.get('id') == schedule_id), None)
            if current and current.get('last_run_id'):
                run_id = str(uuid.UUID(current['last_run_id']))
                break
            time.sleep(1)
        if run_id is None:
            raise RuntimeError('Temporal tick did not admit a run before timeout; trigger will not be repeated')
        workflow_id, workflow_run_id = tick_execution(temporal.describe(schedule_id), schedule_id)
        while time.monotonic() < deadline:
            actual = workflow_result(temporal.history(workflow_id, workflow_run_id), schedule_id)
            if actual is not None:
                if actual != run_id:
                    raise RuntimeError('Temporal tick result did not match the admitted API run')
                break
            time.sleep(1)
        else:
            raise RuntimeError('Temporal tick admission result was not confirmed')
        print(f'Temporal schedule agent-proactive-{schedule_id}: tick {workflow_id} admitted run {run_id}', flush=True)
        status, _ = mutation('POST', f'/schedules/{schedule_id}/pause', key=str(uuid.uuid4()))
        helpers.expect(status, {200}, 'pause future occurrences')
        await_state('paused')
        print(f'run {run_id}: admitted; future occurrences paused', flush=True)
        inbox_item = None
        while time.monotonic() < deadline:
            status, run = request('GET', '/runs/' + run_id)
            helpers.expect(status, {200}, 'run status')
            state = run['state']['status']
            if state in ('failed', 'cancelled', 'uncertain'):
                raise RuntimeError('public research run entered ' + state + '; retained run ' + run_id)
            status, items = request('GET', '/inbox')
            helpers.expect(status, {200}, 'inbox listing')
            inbox_item = next((item for item in items if item.get('run_id') == run_id), None)
            if state == 'completed' and inbox_item and inbox_item.get('status') == 'completed':
                break
            time.sleep(2)
        else:
            raise RuntimeError('run/inbox did not complete before the timeout; retained run ' + run_id)
        artifact_id = str(uuid.UUID(inbox_item['artifact_id']))
        status, artifact = request('GET', '/artifacts/' + artifact_id)
        helpers.expect(status, {200}, 'report retrieval')
        if artifact.get('run_id') != run_id or artifact.get('kind') != 'report':
            raise RuntimeError('inbox referenced the wrong report')
        if artifact.get('test_only') is not (mode == 'synthetic'):
            raise RuntimeError('report marker did not match the advertised research mode')
        item_id = str(uuid.UUID(inbox_item['id']))
        status, _ = mutation('POST', f'/inbox/{item_id}/read', key=str(uuid.uuid4()))
        helpers.expect(status, {204}, 'inbox read')
        status, items = request('GET', '/inbox')
        helpers.expect(status, {200}, 'inbox read verification')
        if not any(item.get('id') == item_id and item.get('read_at') for item in items):
            raise RuntimeError('inbox read state was not persisted')
        status, _ = mutation('POST', f'/inbox/{item_id}/dismiss', key=str(uuid.uuid4()))
        helpers.expect(status, {204}, 'inbox dismissal')
        status, items = request('GET', '/inbox')
        helpers.expect(status, {200}, 'inbox dismissal verification')
        if any(item.get('id') == item_id for item in items):
            raise RuntimeError('dismissed inbox item remains visible')
        print(f'run {run_id}: report {artifact_id} retrieved; inbox read/dismiss passed (mode {mode}; quality not independently verified)')
    finally:
        cleanup_ok = False
        try:
            # Recover the ID with the original key, not a second schedule.
            if schedule_id is None and creation_attempted:
                try:
                    status, record = mutation('POST', '/schedules', body, create_key)
                    if status in (200, 201):
                        schedule_id = str(uuid.UUID(record['id']))
                except (RuntimeError, KeyError, TypeError, ValueError):
                    pass
                if schedule_id is None:
                    try:
                        matching = [item for item in schedules() if item.get('name') == name]
                        if len(matching) == 1:
                            schedule_id = str(uuid.UUID(matching[0]['id']))
                    except (RuntimeError, KeyError, TypeError, ValueError):
                        pass
                if schedule_id is None:
                    raise RuntimeError('SCHEDULE CLEANUP NOT CONFIRMED: inspect owner schedule named ' + name + '; creation outcome remains unknown')
            if schedule_id is not None:
                for _ in range(3):
                    try:
                        status, _ = request('DELETE', f'/schedules/{schedule_id}', key=cleanup_key)
                        if status == 204 and not any(item.get('id') == schedule_id for item in schedules()):
                            cleanup_ok = True
                            print(f'schedule {schedule_id}: deleted; future research admissions fenced', flush=True)
                            break
                    except RuntimeError:
                        pass
                    time.sleep(1)
                if not cleanup_ok:
                    raise RuntimeError('SCHEDULE CLEANUP NOT CONFIRMED: pause/delete schedule ' + schedule_id + ' before leaving it unattended')
                if temporal is not None:
                    provider_deadline = time.monotonic() + 45
                    direct_delete_attempted = False
                    while time.monotonic() < provider_deadline:
                        try:
                            if temporal.deleted(schedule_id):
                                print(f'Temporal schedule agent-proactive-{schedule_id}: absence confirmed', flush=True)
                                break
                        except RuntimeError:
                            time.sleep(1)
                            continue
                        if not direct_delete_attempted:
                            # DB tombstone is already committed. Delete only this
                            # exact smoke schedule if reconciliation is delayed.
                            direct_delete_attempted = True
                            try:
                                temporal.delete(schedule_id)
                            except RuntimeError:
                                pass  # Observe; do not blindly repeat a mutation.
                        time.sleep(1)
                    else:
                        raise RuntimeError('DB deletion confirmed but TEMPORAL CLEANUP NOT CONFIRMED for agent-proactive-' + schedule_id)
        finally:
            if temporal is not None:
                temporal.close()
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        print('proactive smoke failed: ' + str(error), file=sys.stderr)
        sys.exit(1)
    except (KeyError, TypeError, ValueError, OSError):
        print('proactive smoke failed: invalid response or local process error; inspect cleanup output', file=sys.stderr)
        sys.exit(1)
