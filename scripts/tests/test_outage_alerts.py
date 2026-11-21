"""Run the outage rules with Python, PyYAML and PROMTOOL=/path/to/promtool."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


class OutageAlerts(unittest.TestCase):
    def test_node_workload_disk_and_inference(self):
        groups = []
        for path in ('cluster/platform/observability/monitoring/node-and-workload-alerts.yaml',
                     'cluster/apps/ai/tensorfold/monitoring.yaml'):
            for doc in yaml.safe_load_all((ROOT / path).read_text()):
                if doc['kind'] == 'PrometheusRule':
                    groups.extend(doc['spec']['groups'])

        series = []

        def add(metric, values='1+0x40', **labels):
            selector = ','.join(f'{key}="{value}"' for key, value in sorted(labels.items()))
            series.append({'series': f'{metric}{{{selector}}}', 'values': values})

        def host(disk, *, reads, read_time, writes, write_time):
            labels = dict(job='node-exporter', instance=disk, device='nvme0n1')
            add('instance_device:node_disk_io_time_weighted_seconds:rate5m', '12+0x40', **labels)
            for name, inc in [('reads_completed', reads), ('read_time_seconds', read_time),
                              ('writes_completed', writes), ('write_time_seconds', write_time)]:
                add(f'node_disk_{name}_total', f'0+{inc}x40', **labels)
            del labels['device']
            add('node_memory_MemAvailable_bytes', '4+0x40', **labels)
            add('node_memory_MemTotal_bytes', '100+0x40', **labels)

        host('192.168.1.19:9100', reads=100, read_time=0.1, writes=0, write_time=0)
        host('192.168.1.20:9100', reads=0, read_time=0, writes=100, write_time=3)
        host('192.168.1.16:9100', reads=100, read_time=0.1, writes=0, write_time=0)

        ksm = {'job': 'kube-state-metrics'}
        for node in ('spark-1', 'eva-1'):
            add('kube_node_spec_unschedulable', '0+0x40', node=node, **ksm)
        add('up', '0+0x40', job='kubelet', instance='192.168.1.19:10250', metrics_path='/metrics', node='spark-1')
        add('up', '0+0x40', job='node-exporter', instance='192.168.1.19:9100')
        add('up', '0+0x40', job='kubelet', instance='192.168.1.16:10250', metrics_path='/metrics', node='eva-1')
        add('up', job='node-exporter', instance='192.168.1.16:9100')
        for pod in ('scheduled', 'pending'):
            labels = dict(ksm, namespace='apps', pod=pod, uid=pod)
            add('kube_pod_status_phase', phase='Pending', **labels)
            add('kube_pod_owner', owner_kind='ReplicaSet', **labels)
        add('kube_pod_info', namespace='apps', pod='scheduled', uid='scheduled', node='spark-1', **ksm)
        # The target fails, disappears, then returns healthy.
        add('up', '0+0x6 stale _ _ 1+0x30', namespace='ai', service='tensorfold-deepseek41')

        checks = []

        def count(alert, expected, at='40m', **labels):
            selector = ','.join(f'{k}="{v}"' for k, v in
                                dict(labels, alertname=alert, alertstate='firing').items())
            checks.append({'expr': f'count(ALERTS{{{selector}}}) or vector(0)', 'eval_time': at,
                           'exp_samples': [{'labels': '{}', 'value': expected}]})

        count('KubeNodeUnavailable', 0, '2m')
        count('KubeNodeUnavailable', 1, '3m', node='spark-1')
        count('KubeNodeUnavailable', 0, node='eva-1')
        count('KubePodNotReady', 1, node='spark-1', pod='scheduled')
        count('KubePodNotReady', 1, node='', pod='pending')
        count('NodeMemoryHighUtilization', 1)
        count('NodeMemoryHighUtilization', 1, instance='192.168.1.16:9100')
        count('NodeDiskIOSaturation', 1, instance='192.168.1.16:9100')
        count('NodeDiskIOSaturation', 1)
        count('SparkDiskIOSaturation', 1)
        count('SparkDiskIOSaturation', 1, instance='192.168.1.20:9100')
        for at in ('5m', '8m'):
            count('DeepSeekInferenceUnavailable', 1, at, namespace='ai', service='tensorfold-deepseek41')
        count('DeepSeekInferenceUnavailable', 0, '10m')

        fixture = {'rule_files': ['rules.yml'], 'evaluation_interval': '1m',
                   'tests': [{'interval': '1m', 'input_series': series, 'promql_expr_test': checks}]}
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'rules.yml').write_text(yaml.safe_dump({'groups': groups}))
            Path(directory, 'test.yml').write_text(yaml.safe_dump(fixture))
            subprocess.run([os.environ.get('PROMTOOL', 'promtool'), 'test', 'rules', 'test.yml'],
                           cwd=directory, check=True)


if __name__ == '__main__':
    unittest.main()
