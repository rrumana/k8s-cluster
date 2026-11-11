#!/usr/bin/env python3
"""PDB-respecting rollout of an OnDelete Vault StatefulSet, one healthy peer at a time."""
import json
import os
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.request

ROOT = Path('/var/run/secrets/kubernetes.io/serviceaccount')
TOKEN = (ROOT / 'token').read_text().strip()
API = 'https://' + os.environ['KUBERNETES_SERVICE_HOST'] + ':' + os.environ.get('KUBERNETES_SERVICE_PORT', '443')
API_TLS = ssl.create_default_context(cafile=str(ROOT / 'ca.crt'))
VAULT_TLS = ssl.create_default_context(cafile='/vault-ca/ca.crt')
NAMESPACE = '/api/v1/namespaces/security/'
STATEFULSET = '/apis/apps/v1/namespaces/security/statefulsets/vault-app-replicated'
ALLOW_HTTP = os.environ.get('ALLOW_LEGACY_HTTP') == 'true'


def api(path, method='GET', data=None):
    request = urllib.request.Request(API + path, method=method,
        headers={'Authorization': 'Bearer ' + TOKEN, 'Content-Type': 'application/json'},
        data=json.dumps(data).encode() if data is not None else None)
    with urllib.request.urlopen(request, context=API_TLS, timeout=15) as response:
        return json.load(response)


def pod_ready(pod):
    return not pod['metadata'].get('deletionTimestamp') and any(
        c['type'] == 'Ready' and c['status'] == 'True' for c in pod.get('status', {}).get('conditions', []))


def health(pod, allow_http=ALLOW_HTTP):
    hostname = pod['metadata']['name'] + '.vault-app-replicated-internal.security.svc.cluster.local'
    path = '/v1/sys/health?standbyok=true&sealedcode=200&uninitcode=200'
    try:
        with urllib.request.urlopen('https://' + hostname + ':8443' + path, context=VAULT_TLS, timeout=3) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError):
        if not allow_http:
            raise
        with urllib.request.urlopen('http://' + pod['status']['podIP'] + ':8200' + path, timeout=3) as response:
            return json.load(response)


def peers():
    selector = 'app.kubernetes.io/name%3Dvault,vault.rcrumana.xyz/generation%3Dapp-replicated'
    return api(NAMESPACE + 'pods?labelSelector=' + selector)['items']


def main():
    deadline = time.monotonic() + 900
    while True:
        sts = api(STATEFULSET)
        if sts['status'].get('observedGeneration', 0) >= sts['metadata']['generation']:
            break
        if time.monotonic() > deadline:
            raise RuntimeError('StatefulSet reconciliation timed out')
        time.sleep(3)
    revision = sts['status']['updateRevision']
    owner = sts['metadata']['uid']
    print('Desired Vault revision: ' + revision, flush=True)
    while True:
        if time.monotonic() > deadline:
            raise RuntimeError('Rollout deadline exceeded; preserve remaining peers and inspect')
        current = api(STATEFULSET)
        if current['metadata']['uid'] != owner or current['status']['updateRevision'] != revision:
            raise RuntimeError('Desired Vault state changed during maintenance')
        pods = peers()
        if len(pods) != 3:
            raise RuntimeError('Expected exactly three Vault peers')
        if not all(pod_ready(p) for p in pods):
            time.sleep(5)
            continue
        states = [(p, health(p)) for p in pods]
        if not all(h['initialized'] and not h['sealed'] for _, h in states):
            time.sleep(5)
            continue
        if sum(not h['standby'] for _, h in states) != 1:
            raise RuntimeError('Expected one active leader and two unsealed standbys')
        old = [(p, h) for p, h in states if p['metadata']['labels'].get('controller-revision-hash') != revision]
        if not old:
            for pod, _ in states:
                verified = health(pod, allow_http=False)
                if verified['sealed'] or not verified['initialized']:
                    raise RuntimeError('TLS peer is not initialized and unsealed')
            print('All three Vault peers are Ready, unsealed, and serving verified TLS', flush=True)
            return
        old.sort(key=lambda item: (not item[1]['standby'], item[0]['metadata']['name']))
        selected = old[0][0]
        name = selected['metadata']['name']
        uid = selected['metadata']['uid']
        # This uses Kubernetes eviction admission and the live PDB, with UID
        # protection. It never removes a PVC, changes Raft membership or unseals.
        print('Evicting one old peer through its PDB: ' + name, flush=True)
        api(NAMESPACE + 'pods/' + name + '/eviction', 'POST', {
            'apiVersion': 'policy/v1', 'kind': 'Eviction', 'metadata': {'name': name, 'namespace': 'security'},
            'deleteOptions': {'preconditions': {'uid': uid}}})
        while True:
            if time.monotonic() > deadline:
                raise RuntimeError('Waiting for replacement exceeded the rollout deadline')
            matches = [p for p in peers() if p['metadata']['name'] == name]
            if matches and matches[0]['metadata']['uid'] != uid and pod_ready(matches[0]):
                candidate = matches[0]
                if candidate['metadata']['labels'].get('controller-revision-hash') != revision:
                    raise RuntimeError('Replacement has an unexpected revision')
                h = health(candidate, allow_http=False)
                if h['initialized'] and not h['sealed']:
                    print(name + ': replacement Ready and unsealed', flush=True)
                    break
            time.sleep(5)


if __name__ == '__main__':
    main()
