#!/usr/bin/env python3
"""Retire an explicit inventory after checking live consumers and object identity.

Local runs are read-only via kubectl get --raw. Writes require --execute inside
the GitOps Job, use its restricted service account, and carry UID/RV guards.
Never print or persist Secret data.
"""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

EXPIRED_TLS = {
    'web': ['k8s-rcrumana-xyz-tls', 'portfolio-k8s-rcrumana-xyz-tls', 'staging-k8s-rcrumana-xyz-tls'],
    'other': ['nas-k8s-rcrumana-xyz-tls', 'router-k8s-rcrumana-xyz-tls'],
    'media': [x + '-k8s-rcrumana-xyz-tls' for x in
              ['immich', 'jellyfin', 'jellyseerr', 'lidarr', 'plex', 'prowlarr', 'qbit', 'qbit-lts', 'qbit-lts2', 'radarr', 'sonarr']],
    'productivity': [x + '-k8s-rcrumana-xyz-tls' for x in
                     ['collabora', 'nextcloud', 'unifi', 'uptime-kuma', 'vaultwarden', 'whiteboard']] + ['unifios-rcrumana-xyz-tls'],
    'ingress-haproxy': ['wildcard-k8s-rcrumana-xyz-tls'],
}
SERVICES = {
    'default': ['argocd-applicationset-controller', 'argocd-dex-server', 'argocd-metrics',
                'argocd-notifications-controller-metrics', 'argocd-repo-server', 'argocd-server-metrics'],
    'search': ['opensearch-logs-logs'],
    'databases': ['admission'],
}
JOBS = {'automation': ['renovate-promoter-29903490', 'renovate-promoter-29902140'],
        'service-mesh': ['linkerd-heartbeat-29873960']}
PVC = 'volsync-src-gitea-shared-storage-backup-cache'
INVENTORY = ['/api/v1/pods', '/apis/apps/v1/deployments', '/apis/apps/v1/statefulsets',
             '/apis/apps/v1/daemonsets', '/apis/apps/v1/replicasets', '/apis/batch/v1/jobs',
             '/apis/batch/v1/cronjobs', '/apis/networking.k8s.io/v1/ingresses',
             '/apis/cert-manager.io/v1/certificates', '/apis/monitoring.coreos.com/v1/servicemonitors',
             '/apis/admissionregistration.k8s.io/v1/validatingwebhookconfigurations',
             '/apis/admissionregistration.k8s.io/v1/mutatingwebhookconfigurations',
             '/apis/gateway.networking.k8s.io/v1/gateways',
             '/apis/gateway.networking.k8s.io/v1/httproutes',
             '/apis/argoproj.io/v1alpha1/applications']


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def named_path(resource, namespace, name):
    return '/api/v1/namespaces/' + namespace + '/' + resource + '/' + name


class API:
    def __init__(self, execute=False):
        self.execute = execute
        self.in_cluster = bool(os.environ.get('KUBERNETES_SERVICE_HOST'))
        if execute and not self.in_cluster:
            raise RuntimeError('Execution is allowed only inside the GitOps Job')
        if self.in_cluster:
            root = Path('/var/run/secrets/kubernetes.io/serviceaccount')
            self.token = (root / 'token').read_text().strip()
            self.context = ssl.create_default_context(cafile=str(root / 'ca.crt'))
            self.base = 'https://' + os.environ['KUBERNETES_SERVICE_HOST'] + ':' + os.environ.get('KUBERNETES_SERVICE_PORT', '443')

    def request(self, path, method='GET', body=None):
        if not self.in_cluster:
            if method != 'GET':
                raise RuntimeError('Local diagnostics are read-only')
            result = subprocess.run(['kubectl', '--request-timeout=30s', 'get', '--raw', path],
                                    capture_output=True, text=True, timeout=40)
            if result.returncode:
                if 'NotFound' in result.stderr:
                    return None
                raise RuntimeError('Read failed for ' + path)
            return json.loads(result.stdout)
        headers = {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'}
        if method == 'PATCH':
            headers['Content-Type'] = 'application/merge-patch+json'
        req = urllib.request.Request(self.base + path, method=method, headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, context=self.context, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f'{method} {path} failed: HTTP {exc.code}') from None

    def delete(self, path, obj):
        meta = obj['metadata']
        if not meta.get('uid') or not meta.get('resourceVersion'):
            raise RuntimeError('Missing deletion identity for ' + path)
        print(('DELETE ' if self.execute else 'WOULD DELETE ') + path, flush=True)
        if self.execute:
            self.request(path, 'DELETE', {'apiVersion': 'v1', 'kind': 'DeleteOptions',
                         'propagationPolicy': 'Background', 'preconditions': {
                             'uid': meta['uid'], 'resourceVersion': meta['resourceVersion']}})


def contains(value, term):
    if isinstance(value, dict):
        return any(contains(v, term) for v in value.values())
    if isinstance(value, list):
        return any(contains(v, term) for v in value)
    return isinstance(value, str) and (value == term or term in value.split('/'))


def consumers(inventory, namespace, name):
    result = []
    for obj in inventory:
        meta = obj['metadata']
        if meta.get('namespace') not in (None, namespace):
            continue
        if obj['kind'] == 'Pod' and obj.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
            continue
        # Inspect desired/current configuration, never status or tracking annotations.
        if contains(obj.get('spec', obj.get('webhooks', [])), name):
            result.append(obj['kind'] + '/' + meta['name'])
    return result


def check_unreferenced(inventory, namespace, name):
    refs = consumers(inventory, namespace, name)
    if refs:
        raise RuntimeError(f'{namespace}/{name} still referenced by ' + ', '.join(refs))


def decoded_certificate(secret):
    pem = base64.b64decode(secret['data']['tls.crt'], validate=True)
    with tempfile.NamedTemporaryFile() as handle:
        handle.write(pem)
        handle.flush()
        return ssl._ssl._test_decode_cert(handle.name)


def check_retired_certificate(secret, name, now):
    cert = decoded_certificate(secret)
    dns = [value for kind, value in cert.get('subjectAltName', []) if kind == 'DNS']
    if not dns or not all(x == 'k8s.rcrumana.xyz' or x.endswith('.k8s.rcrumana.xyz') or
                           (name == 'unifios-rcrumana-xyz-tls' and x == 'unifios.rcrumana.xyz') for x in dns):
        raise RuntimeError('Unexpected certificate identity for ' + name)
    expiry = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert['notAfter']), timezone.utc)
    if name != 'wildcard-k8s-rcrumana-xyz-tls' and expiry >= now:
        raise RuntimeError('Certificate is still valid: ' + name)


def check_failed_job(job, cron):
    status = job.get('status', {})
    failure = next((x for x in status.get('conditions', []) if x['type'] == 'Failed' and x['status'] == 'True'), None)
    owner = next((x for x in job['metadata'].get('ownerReferences', []) if x['kind'] == 'CronJob'), None)
    if not failure or status.get('active', 0) or not owner or not cron:
        raise RuntimeError('Job is not a completed failed CronJob attempt')
    if owner['uid'] != cron['metadata']['uid']:
        raise RuntimeError('CronJob identity changed')
    success = cron.get('status', {}).get('lastSuccessfulTime')
    if not success or timestamp(success) <= timestamp(failure['lastTransitionTime']):
        raise RuntimeError('CronJob has not recovered after this failure')


def check_cache(pvc, source, inventory):
    if pvc.get('status', {}).get('phase') != 'Pending' or pvc['spec'].get('volumeName'):
        raise RuntimeError('Cache claim is no longer an unbound Pending claim')
    if pvc['spec'].get('accessModes') != ['ReadWriteMany'] or pvc['spec'].get('storageClassName') != 'ceph-block-app-replicated':
        raise RuntimeError('Cache claim configuration changed')
    if source['spec'].get('paused') is not True or source['spec']['restic'].get('cacheAccessModes') != ['ReadWriteOnce']:
        raise RuntimeError('Corrected paused ReplicationSource has not reconciled')
    owners = pvc['metadata'].get('ownerReferences', [])
    if not any(x['kind'] == 'ReplicationSource' and x['uid'] == source['metadata']['uid'] for x in owners):
        raise RuntimeError('Cache claim owner changed')
    check_unreferenced(inventory, 'development', PVC)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    api = API(args.execute)
    inventory = []
    for path in INVENTORY:
        response = api.request(path)
        if response is None:
            raise RuntimeError('Consumer inventory unavailable: ' + path)
        for obj in response['items']:
            obj.setdefault('kind', response['kind'].removesuffix('List'))
            inventory.append(obj)
    # HAProxy's fallback reference lives in a ConfigMap, not its Pod template.
    cm = api.request(named_path('configmaps', 'ingress-haproxy', 'haproxy-ingress'))
    if not cm or cm.get('data', {}).get('default-ssl-certificate') != 'ingress-haproxy/wildcard-rcrumana-xyz-tls':
        raise RuntimeError('HAProxy has not switched to the replacement default certificate')
    now = datetime.now(timezone.utc)
    # The retired Gateway experiment is outside today's Ingress manifests.
    # Remove only its two old-domain routes before retiring its certificate.
    for namespace, name in [('argocd', 'argocd'), ('ingress-haproxy', 'http-to-https-redirect')]:
        path = f'/apis/gateway.networking.k8s.io/v1/namespaces/{namespace}/httproutes/{name}'
        route = api.request(path)
        if route is None:
            continue
        hosts = route['spec'].get('hostnames', [])
        parents = route['spec'].get('parentRefs', [])
        if not hosts or not all(x.endswith('.k8s.rcrumana.xyz') for x in hosts) or not parents or not all(
                p['name'] == 'public' and p.get('namespace', namespace) == 'ingress-haproxy' for p in parents):
            raise RuntimeError('Retired HTTPRoute configuration changed: ' + name)
        api.delete(path, route)
        inventory = [x for x in inventory if x['metadata'].get('uid') != route['metadata']['uid']]
    path = '/apis/gateway.networking.k8s.io/v1/namespaces/ingress-haproxy/gateways/public'
    gateway = api.request(path)
    if gateway is not None:
        listeners = gateway['spec'].get('listeners', [])
        if not listeners or not all(x.get('hostname', '').endswith('.k8s.rcrumana.xyz') for x in listeners):
            raise RuntimeError('Retired Gateway listeners changed')
        if any(x['kind'] == 'Application' and x['metadata']['name'] == 'haproxy-gateway' for x in inventory):
            raise RuntimeError('Retired Gateway Application is still present')
        check_unreferenced(inventory, 'ingress-haproxy', 'public')
        api.delete(path, gateway)
        inventory = [x for x in inventory if x['metadata'].get('uid') != gateway['metadata']['uid']]
    for namespace, names in EXPIRED_TLS.items():
        for name in names:
            path = named_path('secrets', namespace, name)
            secret = api.request(path)
            if secret is None:
                continue
            check_unreferenced(inventory, namespace, name)
            check_retired_certificate(secret, name, now)
            api.delete(path, secret)
    for namespace, names in SERVICES.items():
        for name in names:
            path = named_path('services', namespace, name)
            service = api.request(path)
            if service is None:
                continue
            check_unreferenced(inventory, namespace, name)
            selector = urllib.parse.urlencode({'labelSelector': 'kubernetes.io/service-name=' + name})
            slices = api.request(f'/apis/discovery.k8s.io/v1/namespaces/{namespace}/endpointslices?' + selector)
            if any(e.get('conditions', {}).get('ready', True) for s in slices['items'] for e in (s.get('endpoints') or [])):
                raise RuntimeError('Service has ready endpoints: ' + namespace + '/' + name)
            api.delete(path, service)
    for namespace, names in JOBS.items():
        for name in names:
            path = '/apis/batch/v1/namespaces/' + namespace + '/jobs/' + name
            job = api.request(path)
            if job is None:
                continue
            owner = next(x for x in job['metadata']['ownerReferences'] if x['kind'] == 'CronJob')
            cron = api.request('/apis/batch/v1/namespaces/' + namespace + '/cronjobs/' + owner['name'])
            check_failed_job(job, cron)
            api.delete(path, job)
    path = named_path('persistentvolumeclaims', 'development', PVC)
    pvc = api.request(path)
    if pvc is not None:
        source = api.request('/apis/volsync.backube/v1alpha1/namespaces/development/replicationsources/gitea-shared-storage-backup')
        check_cache(pvc, source, inventory)
        api.delete(path, pvc)
    path = named_path('services', 'other', 'opnsense-https')
    service = api.request(path)
    if service['spec'].get('selector'):
        expected = {'app.kubernetes.io/name': 'opnsense', 'app.kubernetes.io/managed-by': 'argocd'}
        if service['spec']['selector'] != expected:
            raise RuntimeError('OPNsense Service selector changed')
        endpoint = api.request('/apis/discovery.k8s.io/v1/namespaces/other/endpointslices/opnsense-https-1')
        if not endpoint or not any(e.get('addresses') == ['192.168.1.1'] and e.get('conditions', {}).get('ready')
                                   for e in endpoint.get('endpoints', [])):
            raise RuntimeError('Expected external OPNsense endpoint is unavailable')
        print('CLEAR inherited OPNsense pod selector', flush=True)
        if api.execute:
            api.request(path, 'PATCH', {'metadata': {'resourceVersion': service['metadata']['resourceVersion']},
                                      'spec': {'selector': None}})
    cm_path = named_path('configmaps', 'argocd', 'argocd-cm')
    cm = api.request(cm_path)
    if cm['data'].get('url') != 'https://argocd.rcrumana.xyz':
        print('UPDATE Argo public URL', flush=True)
        if api.execute:
            api.request(cm_path, 'PATCH', {'metadata': {'resourceVersion': cm['metadata']['resourceVersion']},
                                         'data': {'url': 'https://argocd.rcrumana.xyz'}})
    print('Explicit retirement inventory completed; no Secret contents logged', flush=True)


if __name__ == '__main__':
    main()
