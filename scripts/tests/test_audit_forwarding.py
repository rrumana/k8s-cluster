"""Exercise the real Fluent Bit audit filters without a cluster or credentials.

Run with FLUENT_BIT_BIN pointing to fluent-bit (or install it on PATH).
"""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
BINARY = os.environ.get('FLUENT_BIT_BIN') or shutil.which('fluent-bit')


@unittest.skipUnless(BINARY, 'fluent-bit executable is required')
class AuditForwarding(unittest.TestCase):
    def test_writes_and_secret_reads_are_forwarded_without_bodies_or_mapping_collisions(self):
        document = yaml.safe_load((ROOT / 'cluster/platform/observability/search/fluent-bit-configmap.yaml').read_text())['data']
        blocks = re.findall(r'(?ms)^\[(?:INPUT|FILTER|OUTPUT)\].*?(?=^\[|\Z)', document['fluent-bit.conf'])
        audit_input = next(x for x in blocks if x.startswith('[INPUT]') and re.search(r'(?m)^\s*Tag\s+audit\.', x))
        filters = [x for x in blocks if x.startswith('[FILTER]') and re.search(r'(?m)^\s*Match\s+audit\.\*\s*$', x)]
        self.assertEqual(len(filters), 4)
        marker = base64.b64encode(b'SYNTHETIC_SECRET_BODY_DO_NOT_FORWARD').decode()
        events = [
            {'auditID': 'write', 'verb': 'patch', 'objectRef': {'resource': 'pods'}, 'requestObject': {'secret': marker}, 'annotations': {'authorization.k8s.io/decision': 'allow'}},
            {'auditID': 'secret-read', 'verb': 'get', 'objectRef': {'resource': 'secrets'}, 'responseObject': {'data': {'password': marker}}},
            {'auditID': 'routine-read', 'verb': 'get', 'objectRef': {'resource': 'configmaps'}},
        ]
        with tempfile.TemporaryDirectory(prefix='audit-filter-test-') as directory:
            directory = Path(directory)
            source = directory / 'events.log'
            source.write_text(''.join(json.dumps(x) + '\n' for x in events))
            parser = directory / 'parsers.conf'
            parser.write_text(document['audit-parsers.conf'])
            audit_input = audit_input.replace('/var/log/kubernetes/audit/audit.log', str(source)).replace('/var/fluent-bit/state/flb_audit.db', str(directory / 'cursor.db'))
            config = directory / 'fluent-bit.conf'
            config.write_text('[SERVICE]\n    Flush 1\n    Grace 1\n    Log_Level error\n    storage.path ' + str(directory / 'storage') + '\n    Parsers_File ' + str(parser) + '\n\n' + audit_input + ''.join(filters) + '[OUTPUT]\n    Name stdout\n    Match audit.*\n    Format json_lines\n')
            proc = subprocess.Popen([BINARY, '-c', str(config)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env={**os.environ, 'NODE_NAME': 'local-check'})
            try:
                output, errors = proc.communicate(timeout=4)
            except subprocess.TimeoutExpired:
                proc.terminate()
                output, errors = proc.communicate(timeout=5)
            self.assertEqual(proc.returncode, 0, errors[-2000:])
        self.assertNotIn(marker, output)
        self.assertNotIn('SYNTHETIC_SECRET_BODY_DO_NOT_FORWARD', output)
        records = [json.loads(x) for x in output.splitlines() if x.startswith('{')]
        self.assertEqual({x['kubernetes_audit']['auditID'] for x in records}, {'write', 'secret-read'})
        for item in records:
            audit = item['kubernetes_audit']
            self.assertEqual(item['stream'], 'kubernetes-audit')
            self.assertEqual(audit['sourceNode'], 'local-check')
            self.assertNotIn('requestObject', audit)
            self.assertNotIn('responseObject', audit)
            self.assertNotIn('annotations', audit)


if __name__ == '__main__':
    unittest.main()
