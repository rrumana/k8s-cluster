#!/usr/bin/env python3
"""Check candidate ARM64 packages without installing them or contacting Kubernetes.

Run from the workstation. Only temporary files are created on the selected Spark;
installed packages, services, containerd configuration and workloads are untouched.
The receipt proves package execution and configuration parsing, not an upgrade.
"""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


REMOTE = r"""
import datetime, gzip, hashlib, json, os, pathlib, subprocess, sys, tempfile, urllib.request

version = sys.argv[1]
if os.uname().machine != 'aarch64':
    raise RuntimeError('Expected an ARM64 Spark host')
catalog_url = 'https://pkgs.k8s.io/core:/stable:/v1.37/deb/Packages.gz'
catalog_bytes = urllib.request.urlopen(catalog_url, timeout=30).read()
catalog = gzip.decompress(catalog_bytes).decode()
selected = {}
for paragraph in catalog.split('\n\n'):
    fields = dict(line.split(': ', 1) for line in paragraph.splitlines()
                  if ': ' in line and not line.startswith(' '))
    name = fields.get('Package')
    if (name in ('kubeadm', 'kubelet', 'kubectl')
            and fields.get('Architecture') == 'arm64'
            and fields.get('Version') == version + '-1.1'):
        selected[name] = fields
if len(selected) != 3:
    raise RuntimeError('The exact candidate ARM64 package set is unavailable')

receipt = {
    'checked_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'hostname': os.uname().nodename,
    'candidate': version,
    'catalog': catalog_url,
    'catalog_sha256': hashlib.sha256(catalog_bytes).hexdigest(),
    'scope': 'Temporary extraction and offline checks only; no package install or Kubernetes API calls',
    'packages': [],
}
with tempfile.TemporaryDirectory(prefix='kagent-k8s-candidate-') as directory:
    root = pathlib.Path(directory)
    environment = dict(os.environ, HOME=directory, KUBECONFIG='/dev/null')
    signed_release = root / 'InRelease'
    verified_release = root / 'Release'
    signed_release.write_bytes(urllib.request.urlopen(
        'https://pkgs.k8s.io/core:/stable:/v1.37/deb/InRelease', timeout=30).read())
    subprocess.run([
        'gpgv', '--keyring', '/etc/apt/keyrings/kubernetes-apt-keyring.gpg',
        '--output', str(verified_release), str(signed_release)
    ], check=True, capture_output=True, timeout=15)
    checksums = verified_release.read_text().split('SHA256:\n', 1)[1]
    expected_catalog = None
    for line in checksums.splitlines():
        if not line.startswith(' '):
            break
        digest, size, filename = line.split()
        if filename == 'Packages.gz':
            expected_catalog = (digest, int(size))
    if expected_catalog != (hashlib.sha256(catalog_bytes).hexdigest(), len(catalog_bytes)):
        raise RuntimeError('Catalog does not match the signed release metadata')
    receipt['apt_metadata_signature_verified'] = True
    for name in ('kubeadm', 'kubelet', 'kubectl'):
        fields = selected[name]
        filename = fields['Filename']
        if not filename.startswith('arm64/') or '..' in filename:
            raise RuntimeError('Unexpected package path')
        url = 'https://pkgs.k8s.io/core:/stable:/v1.37/deb/' + filename
        data = urllib.request.urlopen(url, timeout=90).read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != fields['SHA256']:
            raise RuntimeError('Package checksum mismatch: ' + name)
        package = root / (name + '.deb')
        package.write_bytes(data)
        extracted = root / name
        subprocess.run(['dpkg-deb', '-x', str(package), str(extracted)],
                       check=True, capture_output=True, timeout=60)
        binary = extracted / 'usr/bin' / name
        arguments = {
            'kubeadm': ['version', '-o', 'short'],
            'kubelet': ['--version'],
            'kubectl': ['version', '--client', '-o', 'json'],
        }[name]
        result = subprocess.run([str(binary), *arguments], env=environment,
                                check=True, capture_output=True, text=True, timeout=30)
        if 'v' + version not in result.stdout:
            raise RuntimeError('Unexpected candidate binary version: ' + name)
        receipt['packages'].append({
            'name': name, 'version': fields['Version'], 'architecture': 'arm64',
            'sha256': digest, 'bytes': len(data), 'execution': 'passed',
        })
    config = root / 'candidate.yaml'
    config.write_text('''apiVersion: kubeadm.k8s.io/v1beta4
kind: ClusterConfiguration
kubernetesVersion: vVERSION
networking:
  podSubnet: "10.44.0.0/16"
  serviceSubnet: "10.45.0.0/16"
controlPlaneEndpoint: "k8s-api.lab.home:6443"
proxy:
  disabled: true
---
apiVersion: kubeadm.k8s.io/v1beta4
kind: InitConfiguration
nodeRegistration:
  criSocket: "unix:///run/containerd/containerd.sock"
---
apiVersion: kubelet.config.k8s.io/v1beta1
kind: KubeletConfiguration
failSwapOn: false
memorySwap:
  swapBehavior: LimitedSwap
'''.replace('VERSION', version))
    result = subprocess.run([
        str(root / 'kubeadm/usr/bin/kubeadm'), 'config', 'validate', '--config', str(config)
    ], env=environment, capture_output=True, text=True, timeout=30)
    receipt['spark_swap_configuration'] = {
        'result': 'passed' if result.returncode == 0 else 'failed',
        'stdout': result.stdout.strip(), 'stderr': result.stderr.strip(),
    }
    if result.returncode:
        print(json.dumps(receipt))
        sys.exit(result.returncode)
    result = subprocess.run([
        str(root / 'kubeadm/usr/bin/kubeadm'), 'config', 'images', 'list', '--config', str(config)
    ], env=environment, check=True, capture_output=True, text=True, timeout=30)
    receipt['candidate_default_control_plane_images'] = result.stdout.splitlines()
    receipt['installed_kubelet_after'] = subprocess.check_output(
        ['kubelet', '--version'], text=True).strip()
receipt['temporary_assets_removed'] = True
print(json.dumps(receipt))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', choices=('spark-1', 'spark-2'), required=True)
    parser.add_argument('--version', default='1.37.2')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'1\.37\.\d+', args.version):
        parser.error('This qualification script accepts only Kubernetes 1.37 patch versions')
    address = {'spark-1': '192.168.1.19', 'spark-2': '192.168.1.20'}[args.host]
    command = [
        'ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', 'ConnectTimeout=5', 'rcrumana@' + address,
        'python3', '-', args.version,
    ]
    result = subprocess.run(command, input=REMOTE, text=True, capture_output=True, timeout=420)
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        if result.stdout:
            print(result.stdout, file=sys.stderr)
        raise SystemExit(result.returncode)
    receipt = json.loads(result.stdout)
    if receipt['hostname'] != args.host:
        raise RuntimeError('Unexpected remote hostname')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))


if __name__ == '__main__':
    main()
