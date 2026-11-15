#!/usr/bin/env python3
"""Local checks only: no Kubernetes, Temporal, or model requests."""
import base64
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('proactive_smoke', pathlib.Path(__file__).with_name('proactive-smoke.py'))
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)
SCHEDULE = 'cfae4047-61c6-42db-9ea9-2bfa1f76ad30'
RUN = '12489346-06f0-4b27-b8fb-5493edf6db14'
WORKFLOW_RUN = '8161b845-dbd9-448e-b7fe-13ee9a36118c'


def payload(value):
    return {'metadata': {'encoding': base64.b64encode(b'json/plain').decode()},
            'data': base64.b64encode(json.dumps(value).encode()).decode()}


def description():
    return {'schedule': {'action': {'startWorkflow': {
        'workflowId': 'proactive-tick-' + SCHEDULE,
        'workflowType': {'name': 'ProactiveTickWorkflow'},
        'taskQueue': {'name': 'agent-proactive'},
        'input': {'payloads': [payload(SCHEDULE)]}}}},
        'info': {'actionCount': '1', 'recentActions': [{'startWorkflowResult': {
            'workflowId': 'proactive-tick-' + SCHEDULE + '-2026-11-15T07:36:34Z', 'runId': WORKFLOW_RUN}}]}}


class SmokeTests(unittest.TestCase):
    def test_schedule_and_tick_match_exact_created_identity(self):
        value = description()
        smoke.validate_schedule(value, SCHEDULE, 'agent-proactive')
        self.assertEqual(smoke.tick_execution(value, SCHEDULE)[1], WORKFLOW_RUN)
        value['schedule']['action']['startWorkflow']['input']['payloads'] = [payload('another-schedule')]
        with self.assertRaises(RuntimeError):
            smoke.validate_schedule(value, SCHEDULE, 'agent-proactive')
        value = description()
        value['info']['actionCount'] = '2'
        with self.assertRaises(RuntimeError):
            smoke.tick_execution(value, SCHEDULE)

    def test_workflow_history_proves_returned_research_run(self):
        history = {'events': [{'workflowExecutionStartedEventAttributes': {
            'workflowType': {'name': 'ProactiveTickWorkflow'}, 'input': {'payloads': [payload(SCHEDULE)]}}}]}
        self.assertIsNone(smoke.workflow_result(history, SCHEDULE))
        history['events'].append({'workflowExecutionCompletedEventAttributes': {'result': {'payloads': [payload(RUN)]}}})
        self.assertEqual(smoke.workflow_result(history, SCHEDULE), RUN)
        with self.assertRaises(RuntimeError):
            smoke.workflow_result(history, 'another-schedule')

    def test_ambiguous_trigger_is_never_repeated(self):
        client = object.__new__(smoke.TemporalClient)
        client.command = ['temporal']
        client.trigger_attempted = False
        with mock.patch.object(smoke.subprocess, 'run', side_effect=subprocess.TimeoutExpired('temporal', 20)) as run:
            with self.assertRaises(RuntimeError):
                client.trigger(SCHEDULE)
            with self.assertRaises(RuntimeError):
                client.trigger(SCHEDULE)
            self.assertEqual(run.call_count, 1)

    def test_only_exact_missing_schedule_response_proves_absence(self):
        client = object.__new__(smoke.TemporalClient)
        client.command = ['temporal']
        missing = subprocess.CompletedProcess([], 1, b'', b'Error: schedule not found\n')
        denied = subprocess.CompletedProcess([], 1, b'', b'Error: permission denied\n')
        with mock.patch.object(smoke.subprocess, 'run', return_value=missing):
            self.assertTrue(client.deleted(SCHEDULE))
        with mock.patch.object(smoke.subprocess, 'run', return_value=denied):
            with self.assertRaises(RuntimeError):
                client.deleted(SCHEDULE)

    def test_mtls_files_are_private_hostname_verified_and_removed(self):
        args = types.SimpleNamespace(temporal_cli=sys.executable, namespace='agent-platform',
            temporal_tls_secret='temporal-client-tls', temporal_kube_namespace='temporal',
            temporal_service='temporal-frontend', temporal_namespace='agent-platform',
            temporal_server_name='temporal-frontend.temporal.svc.cluster.local')
        fake_key = b'LOCAL TEST KEY; NOT A CREDENTIAL'
        secret = json.dumps({'data': {name: base64.b64encode(fake_key).decode()
                                     for name in ('ca.crt', 'tls.crt', 'tls.key')}}).encode()
        sock = mock.MagicMock()
        sock.getsockname.return_value = ('127.0.0.1', 43210)
        sock.connect_ex.return_value = 0
        socket_context = mock.MagicMock()
        socket_context.__enter__.return_value = sock
        forward = mock.MagicMock()
        forward.poll.return_value = None
        with mock.patch.object(smoke.subprocess, 'check_output', return_value=secret), \
             mock.patch.object(smoke.subprocess, 'Popen', return_value=forward), \
             mock.patch.object(smoke.socket, 'socket', return_value=socket_context):
            client = smoke.TemporalClient(args)
            try:
                client.open()
                root = pathlib.Path(client.directory.name)
                for name in ('ca.crt', 'tls.crt', 'tls.key'):
                    self.assertEqual(os.stat(root / name).st_mode & 0o777, 0o600)
                self.assertIn('--tls=true', client.command)
                index = client.command.index('--tls-server-name')
                self.assertEqual(client.command[index + 1], args.temporal_server_name)
                self.assertNotIn('--tls-disable-host-verification', client.command)
                self.assertNotIn(fake_key.decode(), ' '.join(client.command))
            finally:
                client.close()
            self.assertFalse(root.exists())
            forward.terminate.assert_called_once()


if __name__ == '__main__':
    unittest.main()
