#!/usr/bin/env python3
"""Exercise Linkerd only inside the isolated VM; never use the host kubeconfig."""
import datetime
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import time

assert socket.gethostname() == 'linkerd137-lab'
ROOT = Path('/root/lab')
K = ['kubectl', '--kubeconfig', str(ROOT / 'kubeconfig'), '--context', 'kind-linkerd137-lab']
receipt = {'started_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'linkerd': 'edge-26.11.1', 'kubernetes': '1.37.2', 'cilium': '1.20.4',
           'cert_manager': '1.21.3', 'checks': {}, 'requests': []}


def run(args, *, data=None, check=True, timeout=180):
    return subprocess.run(args, input=data, capture_output=True, text=True,
                          check=check, timeout=timeout)


def k(*args, **kwargs):
    return run([*K, *args], **kwargs)


def passed(name, evidence=True):
    receipt['checks'][name] = evidence
    print(name + ': passed', flush=True)


def request(client, url, expected, forged=False):
    args = ['exec', '-n', 'mesh-test', client, '-c', 'client', '--',
            'curl', '-sS', '--max-time', '5', '-w', '\n%{http_code}']
    if forged:
        args += ['-H', 'l5d-client-id: allowed.mesh-test.serviceaccount.identity.service-mesh.cluster.local']
    result = k(*args, url, check=False, timeout=15)
    body, _, code = result.stdout.rpartition('\n')
    entry = {'client': client, 'url': url, 'status': code, 'forged_identity_header': forged}
    receipt['requests'].append(entry)
    assert result.returncode == 0 and code == str(expected), entry
    if expected == 200:
        assert body.strip() == 'linkerd137-pass', entry


def cni_hashes():
    result = {}
    for node in ['linkerd137-lab-control-plane', 'linkerd137-lab-worker', 'linkerd137-lab-worker2']:
        raw = run(['docker', 'exec', node, 'cat', '/etc/cni/net.d/05-cilium.conflist']).stdout
        plugins = [p['type'] for p in json.loads(raw)['plugins']]
        assert plugins == ['cilium-cni', 'linkerd-cni'], (node, plugins)
        result[node] = hashlib.sha256(raw.encode()).hexdigest()
    return result


try:
    nodes = json.loads(k('get', 'nodes', '-o', 'json').stdout)['items']
    assert len(nodes) == 3
    for node in nodes:
        assert node['metadata']['name'].startswith('linkerd137-lab-')
        assert node['status']['nodeInfo']['kubeletVersion'] == 'v1.37.2'
    passed('exact_kubernetes_version', [{
        'node': n['metadata']['name'], 'runtime': n['status']['nodeInfo']['containerRuntimeVersion'],
        'kernel': n['status']['nodeInfo']['kernelVersion']
    } for n in nodes])
    before = cni_hashes()
    passed('cilium_linkerd_cni_chain', before)
    # Each run starts from a clean synthetic namespace, including old policies.
    k('delete', 'namespace', 'mesh-test', '--ignore-not-found', '--wait=true', '--timeout=90s', timeout=100)
    k('apply', '-f', str(ROOT / 'workloads.yaml'))
    k('rollout', 'status', 'deployment/server', '-n', 'mesh-test', '--timeout=5m', timeout=330)
    k('wait', '-n', 'mesh-test', '--for=condition=Ready', 'pod', '--all', '--timeout=5m', timeout=330)
    pods = json.loads(k('get', 'pods', '-n', 'mesh-test', '-o', 'json').stdout)['items']
    servers = [p for p in pods if p['metadata'].get('labels', {}).get('app') == 'server']
    assert len(servers) == 2 and len({p['spec']['nodeName'] for p in servers}) == 2
    for pod in pods:
        names = [c['name'] for c in pod['spec'].get('initContainers', []) + pod['spec']['containers']]
        assert ('linkerd-proxy' in names) == (pod['metadata']['name'] != 'plaintext')
    passed('automatic_injection_and_cross_node_placement', [{
        'pod': p['metadata']['name'], 'node': p['spec']['nodeName'], 'ip': p['status']['podIP']
    } for p in pods])
    service = 'http://server.mesh-test.svc.cluster.local:8080/'
    for client in ['allowed', 'denied', 'plaintext']:
        request(client, service, 200)
    passed('baseline_connectivity_all_clients')
    k('apply', '-f', str(ROOT / 'policy.yaml'))
    for attempt in range(30):
        result = k('exec', '-n', 'mesh-test', 'denied', '-c', 'client', '--',
                   'curl', '-sS', '--max-time', '3', '-o', '/dev/null', '-w', '%{http_code}', service)
        if result.stdout == '403':
            break
        time.sleep(1)
    else:
        raise AssertionError('Authorization policy did not converge')
    for url in [service, *['http://' + p['status']['podIP'] + ':8080/' for p in servers]]:
        request('allowed', url, 200)
        request('denied', url, 403)
        request('plaintext', url, 403)
    request('denied', service, 403, forged=True)
    passed('service_account_authorization_and_plaintext_denial')
    metrics = k('exec', '-n', 'mesh-test', 'allowed', '-c', 'client', '--',
                'curl', '-sS', 'http://127.0.0.1:4191/metrics').stdout
    tls = [line for line in metrics.splitlines() if 'tls="true"' in line
           and 'server.mesh-test.serviceaccount.identity.service-mesh.cluster.local' in line
           and not line.startswith('#') and float(line.rsplit(' ', 1)[1]) > 0]
    assert tls, 'No positive mTLS metric for the test server identity'
    passed('mtls_metrics', tls)
    invalid_profile = {'apiVersion': 'linkerd.io/v1alpha2', 'kind': 'ServiceProfile',
        'metadata': {'name': 'invalid.mesh-test.svc.cluster.local', 'namespace': 'mesh-test'},
        'spec': {'routes': [{'name': 'invalid-timeout',
                            'condition': {'method': 'GET', 'pathRegex': '/protected'},
                            'timeout': 'one-second'}]}}
    result = k('create', '-f', '-', data=json.dumps(invalid_profile), check=False)
    assert (result.returncode != 0 and 'denied the request' in result.stderr
            and 'invalid timeout' in result.stderr), result.stderr
    passed('service_profile_validation_webhook', result.stderr.strip())

    # Keep making new HTTP connections while the two destination replicas roll.
    traffic = subprocess.Popen([*K, 'exec', '-n', 'mesh-test', 'allowed', '-c', 'client', '--',
        'sh', '-c', 'i=0; while [ "$i" -lt 200 ]; do curl -s --max-time 2 -o /dev/null '
        '-w "%{http_code}\\n" http://server.mesh-test.svc.cluster.local:8080/; '
        'i=$((i+1)); sleep 0.1; done'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    k('rollout', 'restart', 'deployment/linkerd-destination', '-n', 'service-mesh')
    k('rollout', 'status', 'deployment/linkerd-destination', '-n', 'service-mesh', '--timeout=3m', timeout=200)
    output, errors = traffic.communicate(timeout=90)
    codes = output.splitlines()
    assert traffic.returncode == 0 and len(codes) == 200 and set(codes) == {'200'}, (codes, errors)
    passed('destination_rollout_under_traffic', {'requests': len(codes), 'failures': 0})

    k('rollout', 'restart', 'daemonset/cilium', '-n', 'kube-system')
    k('rollout', 'status', 'daemonset/cilium', '-n', 'kube-system', '--timeout=5m', timeout=330)
    assert cni_hashes() == before
    request('allowed', service, 200)
    request('denied', service, 403)
    passed('cilium_restart_preserves_cni_chain_and_authorization')
    fresh = {'apiVersion': 'v1', 'kind': 'Pod',
        'metadata': {'name': 'fresh', 'namespace': 'mesh-test'},
        'spec': {'serviceAccountName': 'allowed',
                 'nodeSelector': {'lab.linkerd.io/role': 'client'},
                 'containers': [{'name': 'client', 'image': 'docker.io/curlimages/curl:8.17.0',
                                 'command': ['sleep', 'infinity']}]}}
    k('create', '-f', '-', data=json.dumps(fresh))
    k('wait', '-n', 'mesh-test', '--for=condition=Ready', 'pod/fresh', '--timeout=3m', timeout=200)
    request('fresh', service, 200)
    passed('fresh_injection_and_cni_after_restart')
    result = run([str(ROOT / 'linkerd'), '--kubeconfig', str(ROOT / 'kubeconfig'),
        '--context', 'kind-linkerd137-lab', '--linkerd-namespace', 'service-mesh',
        '--cni-namespace', 'service-mesh',
        'check', '--proxy', '--namespace', 'mesh-test'], check=False, timeout=180)
    (ROOT / 'results/linkerd-proxy-check.txt').write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    passed('linkerd_proxy_check')
    receipt['result'] = 'passed'
except Exception as error:
    receipt['result'] = 'failed'
    receipt['error'] = str(error)
    raise
finally:
    receipt['finished_at_utc'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    (ROOT / 'results/runtime-qualification.json').write_text(json.dumps(receipt, indent=2) + '\n')
