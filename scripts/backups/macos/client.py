"""Run restic using the device's native Keychain item and optional wired relay."""
import argparse
from contextlib import contextmanager
import json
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

def set_automatic(enabled):
    path = BASE / 'auto-archive-config.json'
    config = json.loads(path.read_text())
    config['enabled'] = enabled
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(config, indent=2) + '\n')
    temporary.replace(path)
    print('Automatic archiving ' + ('enabled.' if enabled else 'paused.'))

def fetch(args, env):
    if len(args) != 2:
        raise SystemExit('Usage: backup-iphone-kaylee fetch SNAPSHOT_ID_OR_latest EMPTY_TARGET')
    identifier, destination = args
    target = Path(destination).expanduser().resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise SystemExit('Restore target must be an empty directory or a new path.')
    selection = ['--latest', '1'] if identifier == 'latest' else [identifier]
    result = subprocess.run(restic_args(['--json', 'snapshots', *selection]), env=env,
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('Could not open that snapshot.')
    snapshots = json.loads(result.stdout)
    if len(snapshots) != 1:
        raise SystemExit('Select one snapshot ID from the snapshots command.')
    snapshot = snapshots[0]
    paths = [p for p in snapshot['paths'] if Path(p).name == 'Backup']
    if len(paths) != 1 or 'iphone-kaylee' not in snapshot.get('tags', []):
        raise SystemExit('Snapshot does not contain a recognized Kaylee Finder backup.')
    if target == (Path.home() / 'Library/Application Support/MobileSync/Backup').resolve():
        set_automatic(False)
        print('Automatic archiving is paused while you restore the phone. Run resume afterward.')
    return subprocess.run(restic_args(['restore', snapshot['id'] + ':' + paths[0],
                                      '--target', str(target), '--verify']), env=env).returncode

if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wired-ip', help='Use this local Ethernet address for RGW traffic')
    parser.add_argument('restic_arguments', nargs=argparse.REMAINDER)
    options = parser.parse_args()
    if not options.restic_arguments:
        parser.error('Provide restic arguments, such as snapshots, backup, check, or restore')
    if options.restic_arguments in (['pause'], ['resume']):
        set_automatic(options.restic_arguments == ['resume'])
        raise SystemExit(0)
    with environment(options.wired_ip) as env:
        if options.restic_arguments[0] == 'fetch':
            raise SystemExit(fetch(options.restic_arguments[1:], env))
        raise SystemExit(subprocess.run(restic_args(options.restic_arguments), env=env).returncode)
