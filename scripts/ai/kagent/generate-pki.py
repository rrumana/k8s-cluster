#!/usr/bin/env python3
"""Generate Substrate signing pools offline, once, in an owner-only JSON file.

The serialized fields and algorithms follow kagent v1.0.0
go/core/pkg/install/substrate_init.go. No private material is printed or committed.
Existing output is preserved; projection into Vault/ESO is a separate step.
"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


def openssl(*arguments):
    return subprocess.check_output(['openssl', *map(str, arguments)], stderr=subprocess.PIPE)


def encoded(data):
    return base64.b64encode(data).decode()


def generate_ca(directory, algorithm):
    private = directory / 'private.pem'
    certificate = directory / 'certificate.pem'
    if algorithm == 'ED25519':
        openssl('genpkey', '-algorithm', 'ED25519', '-out', private)
    else:
        openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', private)
    openssl('req', '-new', '-x509', '-key', private, '-days', '365',
            '-subj', '/CN=' + secrets.token_hex(16),
            '-addext', 'basicConstraints=critical,CA:TRUE',
            '-addext', 'keyUsage=critical,digitalSignature,keyCertSign', '-out', certificate)
    key_der = openssl('pkcs8', '-topk8', '-nocrypt', '-in', private, '-outform', 'DER')
    cert_der = openssl('x509', '-in', certificate, '-outform', 'DER')
    openssl('pkey', '-in', private, '-check', '-noout')
    openssl('verify', '-CAfile', certificate, certificate)
    pool = {'CAs': [{'ID': '1', 'SigningKeyPKCS8': encoded(key_der),
                     'RootCertificateDER': encoded(cert_der)}], 'ActiveForSigning': '1'}
    return {'pool': json.dumps(pool, separators=(',', ':')),
            'tls.crt': certificate.read_text(), 'tls.key': private.read_text()}


def generate_jwt(directory):
    private = directory / 'jwt.pem'
    openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', private)
    key_der = openssl('pkcs8', '-topk8', '-nocrypt', '-in', private, '-outform', 'DER')
    public_der = openssl('pkey', '-in', private, '-pubout', '-outform', 'DER')
    point = public_der[-65:]
    if point[0] != 4:
        raise RuntimeError('Expected an uncompressed P-256 public key')
    b64url = lambda value: base64.urlsafe_b64encode(value).decode().rstrip('=')
    jwks = {'keys': [{'kty': 'EC', 'crv': 'P-256', 'kid': '1', 'alg': 'ES256',
                      'use': 'sig', 'x': b64url(point[1:33]), 'y': b64url(point[33:])}]}
    pool = {'Authorities': [{'ID': '1', 'Algorithm': 'ES256',
                             'SigningKeyPKCS8': encoded(key_der)}], 'ActiveForSigning': '1'}
    return {'pool': json.dumps(pool, separators=(',', ':')),
            'jwks': json.dumps(jwks, separators=(',', ':'))}


def validate(entries):
    expected = {
        ('ate-system', 'actor-id-ca-pool'),
        ('ate-system', 'egress-mitm-ca-pool'),
        ('podcertificate-controller-system', 'service-dns-ca-pool'),
        ('podcertificate-controller-system', 'pod-identity-ca-pool'),
        ('podcertificate-controller-system', 'postgres-ca-pool'),
        ('ate-system', 'actor-id-jwt-pool'),
        ('ate-system', 'actor-id-ca-certs'),
    }
    actual = {(entry['namespace'], entry['name']) for entry in entries}
    if actual != expected or len(entries) != len(expected):
        raise RuntimeError('Incomplete or unexpected pool inventory; refusing to regenerate')
    for entry in entries:
        data = entry['data']
        if entry['type'] != 'kubernetes.io/tls':
            continue
        pool = json.loads(data['pool'])
        if pool['ActiveForSigning'] != '1' or len(pool['CAs']) != 1:
            raise RuntimeError('Unexpected CA pool format')
        ca = pool['CAs'][0]
        with tempfile.TemporaryDirectory(prefix='kagent-pki-verify-') as temporary:
            directory = Path(temporary)
            certificate = directory / 'certificate.pem'
            private = directory / 'private.pem'
            certificate.write_text(data['tls.crt'])
            private.write_text(data['tls.key'])
            if openssl('x509', '-in', certificate, '-outform', 'DER') != base64.b64decode(ca['RootCertificateDER'], validate=True):
                raise RuntimeError('Pool certificate differs from the projected certificate')
            if openssl('pkcs8', '-topk8', '-nocrypt', '-in', private, '-outform', 'DER') != base64.b64decode(ca['SigningKeyPKCS8'], validate=True):
                raise RuntimeError('Pool private key differs from the projected key')
            if openssl('pkey', '-in', private, '-pubout') != openssl('x509', '-in', certificate, '-pubkey', '-noout'):
                raise RuntimeError('CA signing key and certificate do not match')
            openssl('verify', '-CAfile', certificate, certificate)
    by_name = {entry['name']: entry['data'] for entry in entries}
    if by_name['actor-id-ca-certs']['ca.crt'] != by_name['actor-id-ca-pool']['tls.crt']:
        raise RuntimeError('Actor public CA projection does not match its signing pool')
    jwt = by_name['actor-id-jwt-pool']
    pool = json.loads(jwt['pool'])
    if pool['ActiveForSigning'] != '1' or len(pool['Authorities']) != 1:
        raise RuntimeError('Unexpected JWT pool format')
    authority = pool['Authorities'][0]
    if authority['ID'] != '1' or authority['Algorithm'] != 'ES256':
        raise RuntimeError('Unexpected JWT signing algorithm')
    with tempfile.TemporaryDirectory(prefix='kagent-jwt-verify-') as temporary:
        private = Path(temporary) / 'private.der'
        private.write_bytes(base64.b64decode(authority['SigningKeyPKCS8'], validate=True))
        point = openssl('pkey', '-inform', 'DER', '-in', private, '-pubout', '-outform', 'DER')[-65:]
    public = json.loads(jwt['jwks'])['keys']
    b64url = lambda value: base64.urlsafe_b64encode(value).decode().rstrip('=')
    if len(public) != 1 or public[0].get('x') != b64url(point[1:33]) or public[0].get('y') != b64url(point[33:]):
        raise RuntimeError('JWT public projection does not match its signing pool')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        if args.output.is_symlink() or args.output.stat().st_mode & 0o077:
            raise RuntimeError('Existing private output has unsafe permissions')
        validate(json.loads(args.output.read_text()))
        print('Existing pool material verified and preserved; no keys regenerated')
        return
    if not args.output.parent.is_dir() or args.output.parent.stat().st_mode & 0o077:
        raise RuntimeError('Create an owner-only output directory first')
    entries = []
    for namespace, name, algorithm in [
        ('ate-system', 'actor-id-ca-pool', 'ED25519'),
        ('ate-system', 'egress-mitm-ca-pool', 'P-256'),
        ('podcertificate-controller-system', 'service-dns-ca-pool', 'ED25519'),
        ('podcertificate-controller-system', 'pod-identity-ca-pool', 'ED25519'),
        ('podcertificate-controller-system', 'postgres-ca-pool', 'ED25519'),
    ]:
        with tempfile.TemporaryDirectory(prefix='kagent-pki-') as temporary:
            data = generate_ca(Path(temporary), algorithm)
        entries.append({'namespace': namespace, 'name': name,
                        'type': 'kubernetes.io/tls', 'data': data})
    with tempfile.TemporaryDirectory(prefix='kagent-jwt-') as temporary:
        entries.append({'namespace': 'ate-system', 'name': 'actor-id-jwt-pool',
                        'type': 'Opaque', 'data': generate_jwt(Path(temporary))})
    actor_ca = next(e for e in entries if e['name'] == 'actor-id-ca-pool')
    entries.append({'namespace': 'ate-system', 'name': 'actor-id-ca-certs',
                    'type': 'Opaque', 'data': {'ca.crt': actor_ca['data']['tls.crt']}})
    validate(entries)
    # Publish only a complete, flushed file and never replace existing keys.
    with tempfile.NamedTemporaryFile(mode='w', dir=args.output.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(entries, output)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
            os.link(temporary, args.output)
        finally:
            temporary.unlink(missing_ok=True)
    for entry in entries:
        public = entry['data'].get('tls.crt') or entry['data'].get('jwks') or entry['data']['ca.crt']
        print(entry['namespace'] + '/' + entry['name'], 'public-sha256=' + hashlib.sha256(public.encode()).hexdigest())


if __name__ == '__main__':
    main()
