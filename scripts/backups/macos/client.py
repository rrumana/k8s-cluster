"""Run restic using the device's native Keychain item and optional wired relay."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import threading

import keychain
import wired_proxy

BASE = Path(__file__).resolve().parent

@contextmanager
def environment(wired_ip=None):
    record = keychain.get()
    if record is None:
        raise RuntimeError('The iphone-kaylee Keychain item is missing')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('AWS_', 'RESTIC_')) and k.lower() not in
           ('https_proxy', 'http_proxy', 'all_proxy', 'no_proxy')}
    cache = BASE / 'cache'
    cache.mkdir(mode=0o700, exist_ok=True)
    env.update(RESTIC_REPOSITORY=record['repository'], RESTIC_PASSWORD=record['password'],
               AWS_ACCESS_KEY_ID=record['access_key_id'], AWS_SECRET_ACCESS_KEY=record['secret_access_key'],
               AWS_DEFAULT_REGION=record['region'], AWS_REGION=record['region'],
               AWS_CONFIG_FILE='/dev/null', AWS_SHARED_CREDENTIALS_FILE='/dev/null',
               AWS_EC2_METADATA_DISABLED='true', AWS_PAGER='', RESTIC_CACHE_DIR=str(cache))
    relay = None
    if wired_ip:
        relay = wired_proxy.Server(('127.0.0.1', 0), wired_proxy.Handler)
        relay.outgoing_ip = wired_ip
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{relay.server_address[1]}'
        env.update(HTTPS_PROXY=url, https_proxy=url, NO_PROXY='', no_proxy='')
    try:
        yield env
    finally:
        if relay:
            relay.shutdown()
            relay.server_close()

def restic_args(args):
    return ['/opt/homebrew/bin/restic', '-o', 's3.bucket-lookup=path', '-o', 's3.connections=8', *args]

if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wired-ip', help='Use this local Ethernet address for RGW traffic')
    parser.add_argument('restic_arguments', nargs=argparse.REMAINDER)
    options = parser.parse_args()
    if not options.restic_arguments:
        parser.error('Provide restic arguments, such as snapshots, backup, check, or restore')
    with environment(options.wired_ip) as env:
        raise SystemExit(subprocess.run(restic_args(options.restic_arguments), env=env).returncode)
