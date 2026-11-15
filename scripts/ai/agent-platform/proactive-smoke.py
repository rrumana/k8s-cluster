#!/usr/bin/env python3
"""Run one owner-authorized public-research schedule and leave no active schedule.

Uses the existing preview smoke's protected Secret read and loopback port-forward.
Creates a retained run/report, reads/dismisses its inbox item, and tombstones the
schedule in finally. This checks orchestration, not independent research quality.
"""
import argparse
import importlib.util
import pathlib
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

module_spec = importlib.util.spec_from_file_location('preview_smoke_helpers', pathlib.Path(__file__).with_name('preview-smoke.py'))
helpers = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(helpers)
API = helpers.API


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--namespace', default='agent-platform')
    parser.add_argument('--service', default='agent-platform-api')
    parser.add_argument('--secret', default='agent-platform-api')
    parser.add_argument('--secret-key', default='BRIDGE_TOKEN')
    parser.add_argument('--owner', default=helpers.OWNER)
    parser.add_argument('--timeout', type=int, default=600)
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
        status, run = mutation('POST', f'/schedules/{schedule_id}/run', key=str(uuid.uuid4()))
        helpers.expect(status, {200, 201}, 'manual occurrence')
        run_id = str(uuid.UUID(run['id']))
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
        if mode == 'synthetic' and artifact.get('test_only') is not True:
            raise RuntimeError('synthetic report lacked its test-only marker')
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
        finally:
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
