"""One-time GitOps Job: initialize only the declared kagent Vault KV records.

The root token is a temporary maintenance input, never a desired-state Secret.
CAS=0 prevents replacing existing credentials. No secret material enters logs.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import urllib.error
import urllib.parse
import urllib.request

PREFIX = '/v1/kv/data/apps/ai/'
TOKEN = None
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE = os.environ.get('VAULT_ADDR', 'https://vault-active.security.svc:8200')


def call(method, path, value=None):
    data = None if value is None else json.dumps(value).encode()
    request = urllib.request.Request(BASE + path, data=data, method=method,
        headers={'X-Vault-Token': TOKEN, 'Content-Type': 'application/json'})
    try:
        with OPENER.open(request, timeout=20) as response:
            return json.load(response) if response.status != 204 else {}
    except urllib.error.HTTPError as error:
        if error.code == 404 and method == 'GET':
            return None
        raise RuntimeError('Vault request failed: ' + method + ' ' + path +
                           ' status=' + str(error.code)) from None


def record(name, expected, factory):
    path = PREFIX + name
    current = call('GET', path)
    if current is None:
        value = factory()
        call('POST', path, {'options': {'cas': 0}, 'data': value})
        current = call('GET', path)
        action = 'initialized'
    else:
        action = 'preserved'
    value = current['data']['data']
    if not set(expected).issubset(value) or any(not isinstance(value[k], str) or
                                               not value[k] for k in expected):
        raise RuntimeError('Existing Vault record has incomplete fields: ' + name)
    print(action + ' ' + name, flush=True)
    return value


def property_name(name, key):
    return name + '_' + key.replace('.', '_')

pool_inventory = [
    ('ate-system', 'actor-id-ca-pool', ('pool', 'tls.crt', 'tls.key')),
    ('ate-system', 'egress-mitm-ca-pool', ('pool', 'tls.crt', 'tls.key')),
    ('podcertificate-controller-system', 'service-dns-ca-pool', ('pool', 'tls.crt', 'tls.key')),
    ('podcertificate-controller-system', 'pod-identity-ca-pool', ('pool', 'tls.crt', 'tls.key')),
    ('podcertificate-controller-system', 'postgres-ca-pool', ('pool', 'tls.crt', 'tls.key')),
    ('ate-system', 'actor-id-jwt-pool', ('pool', 'jwks')),
    ('ate-system', 'actor-id-ca-certs', ('ca.crt',)),
]
expected = [property_name(name, key) for _, name, keys in pool_inventory for key in keys]

def new_pools():
    subprocess.run(['/bin/python3', '/app/generate-pki.py', '--output', '/scratch/private/pools.json'],
                   check=True, stdout=subprocess.DEVNULL)
    entries = json.loads(Path('/scratch/private/pools.json').read_text())
    return {property_name(entry['name'], key): value
            for entry in entries for key, value in entry['data'].items()}

def validated_leader(value):
    address = urllib.parse.urlsplit(value)
    hosts = {f'vault-app-replicated-{n}.vault-app-replicated-internal.security.svc.cluster.local' for n in range(3)}
    if (address.scheme != 'https' or address.hostname not in hosts or address.port != 8443
            or address.username or address.password or address.path not in ('', '/')
            or address.query or address.fragment):
        raise RuntimeError('Vault advertised an unexpected leader address')
    return value.rstrip('/')


def main():
    global TOKEN, BASE
    TOKEN = Path('/bootstrap-auth/token').read_text().strip()
    Path('/scratch/private').mkdir(mode=0o700, exist_ok=True)
    Path('/scratch/private').chmod(0o700)
    leader = call('GET', '/v1/sys/leader')
    BASE = validated_leader(leader['leader_address'])

    module_spec = importlib.util.spec_from_file_location('generate_pki', '/app/generate-pki.py')
    pki = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(pki)

    values = record('kagent-pki', expected, new_pools)
    entries = [{'namespace': namespace, 'name': name,
                'type': 'kubernetes.io/tls' if 'tls.key' in keys else 'Opaque',
                'data': {key: values[property_name(name, key)] for key in keys}}
               for namespace, name, keys in pool_inventory]
    pki.validate(entries)
    record('kagent-postgres', ['kagent-owner-password', 'kagent-readwrite-password',
                             'substrate-owner-password', 'substrate-readwrite-password'],
           lambda: {key: secrets.token_urlsafe(48) for key in [
               'kagent-owner-password', 'kagent-readwrite-password',
               'substrate-owner-password', 'substrate-readwrite-password']})
    record('kagent-model', ['api-key'], lambda: {'api-key': secrets.token_urlsafe(48)})
    record('kagent-oidc', ['client-secret', 'cookie-secret'], lambda: {
        'client-secret': secrets.token_urlsafe(48),
        'cookie-secret': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()})
    Path('/scratch/private/pools.json').unlink(missing_ok=True)
    print('Declared kagent credential records verified; no existing credential replaced')


if __name__ == '__main__':
    main()
