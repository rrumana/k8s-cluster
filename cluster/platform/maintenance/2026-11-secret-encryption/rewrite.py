"""Re-encode existing Kubernetes Secrets without altering their content.

Runs only with --execute in a temporary GitOps Job. Never logs Secret values.
Uses fresh resource versions, checks UIDs and validates the update response.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


class APIError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__('Kubernetes API returned status ' + str(status))


class API:
    def __init__(self):
        root = Path('/var/run/secrets/kubernetes.io/serviceaccount')
        self.token = (root / 'token').read_text().strip()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(root / 'ca.crt'))))

    def request(self, method, path, value=None):
        request = urllib.request.Request('https://kubernetes.default.svc' + path,
            data=None if value is None else json.dumps(value).encode(), method=method,
            headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise APIError(error.code) from None


def verify_metrics_read_denied(api):
    # The rewrite identity can update Secrets, but must not inherit metrics or
    # administrator permissions. Its bound token stays inside the Job.
    for address in ['192.168.1.16', '192.168.1.17', '192.168.1.18']:
        request = urllib.request.Request('https://' + address + ':12381/metrics',
            headers={'Authorization': 'Bearer ' + api.token})
        try:
            with api.opener.open(request, timeout=15):
                raise RuntimeError('Temporary rewrite identity unexpectedly has metrics access')
        except urllib.error.HTTPError as error:
            if error.code != 403:
                raise APIError(error.code) from None
    print('Verified temporary rewrite identity receives HTTP 403 on all three metrics proxies', flush=True)


def content(secret):
    return (secret.get('data') or {}, secret.get('type') or 'Opaque', bool(secret.get('immutable', False)))


def rewrite_one(api, metadata):
    namespace, name, uid = (metadata[k] for k in ['namespace', 'name', 'uid'])
    path = '/api/v1/namespaces/' + urllib.parse.quote(namespace, safe='') + '/secrets/' + urllib.parse.quote(name, safe='')
    for attempt in range(5):
        try:
            current = api.request('GET', path)
        except APIError as error:
            if error.status == 404:
                return 'deleted'
            raise
        if current['metadata']['uid'] != uid:
            return 'replaced'
        if current['metadata'].get('deletionTimestamp'):
            return 'deleting'
        if not current['metadata'].get('resourceVersion'):
            raise RuntimeError('Refusing an update without a resource version')
        before = content(current)
        try:
            result = api.request('PUT', path, current)
        except APIError as error:
            if error.status == 404:
                return 'deleted'
            if error.status == 409:
                time.sleep(0.1 * (attempt + 1))
                continue
            raise
        if result['metadata']['uid'] != uid or content(result) != before:
            raise RuntimeError('Secret identity or content changed unexpectedly during rewrite')
        return 'rewritten'
    raise RuntimeError('Secret remained in conflict after five fresh-version attempts')


def run(api):
    counts = Counter()
    namespaces = Counter()
    continuation = ''
    while True:
        path = '/api/v1/secrets?limit=25'
        if continuation:
            path += '&continue=' + urllib.parse.quote(continuation, safe='')
        page = api.request('GET', path)
        for item in page.get('items', []):
            result = rewrite_one(api, item['metadata'])
            counts[result] += 1
            if result == 'rewritten':
                namespaces[item['metadata']['namespace']] += 1
        continuation = page.get('metadata', {}).get('continue', '')
        if not continuation:
            break
    return {'results': dict(counts), 'rewrittenByNamespace': dict(namespaces)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    if not args.execute:
        parser.error('requires --execute inside the approved GitOps maintenance Job')
    api = API()
    verify_metrics_read_denied(api)
    print(json.dumps(run(api)), flush=True)
