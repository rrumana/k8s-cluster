#!/usr/bin/env python3
"""Copy only the new model cache over the private CX7 link, using a temporary rsync receiver."""
from pathlib import Path
import subprocess
import sys
import time

HEAD = 'rcrumana@192.168.1.19'
WORKER = 'rcrumana@192.168.1.20'
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8']
CONFIG = '''pid file = /tmp/deepseek41-rsync.pid
lock file = /tmp/deepseek41-rsync.lock
log file = /tmp/deepseek41-rsync.log
use chroot = false
munge symlinks = false
max connections = 1
[stage]
path = /var/lib/ai/models/deepseek41-1214
read only = false
hosts allow = 192.168.100.10
hosts deny = *
'''
CLEANUP = '''python3 - <<'PY'
import os
from pathlib import Path
import signal
p = Path('/tmp/deepseek41-rsync.pid')
if p.is_file():
    pid = int(p.read_text().strip())
    cmd = Path(f'/proc/{pid}/cmdline')
    if cmd.exists() and b'/tmp/deepseek41-rsync.conf' in cmd.read_bytes():
        os.kill(pid, signal.SIGTERM)
for name in ['deepseek41-rsync.conf', 'deepseek41-rsync.pid', 'deepseek41-rsync.lock']:
    Path('/tmp', name).unlink(missing_ok=True)
PY'''


def main():
    if sys.argv[1:] not in (['--execute'], ['--execute', '--inputs-only']):
        raise SystemExit('Usage: transfer.py --execute [--inputs-only] (run only with serving stopped)')
    inputs_only = '--inputs-only' in sys.argv
    receipt = 'download-receipt.json' if inputs_only else 'prepared.json'
    subprocess.run(SSH+[HEAD, 'test -f /var/lib/ai/models/deepseek41-1214/'+receipt], check=True)
    subprocess.run(SSH+[WORKER, 'mkdir -p /var/lib/ai/models/deepseek41-1214 && cat > /tmp/deepseek41-rsync.conf'],
                   input=CONFIG, text=True, check=True)
    with Path('/tmp/deepseek41-rsync-receiver.log').open('a') as log:
        receiver = subprocess.Popen(SSH+[WORKER,
            'rsync --daemon --no-detach --address=192.168.100.11 --port=28731 --config=/tmp/deepseek41-rsync.conf'],
            stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(20):
                if receiver.poll() is not None:
                    raise RuntimeError('temporary receiver exited; inspect its local log')
                probe = subprocess.run(SSH+[HEAD, 'rsync --list-only rsync://192.168.100.11:28731/stage/'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if probe.returncode == 0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('private CX7 receiver did not become reachable')
            exclusions = "--exclude='/rank-cache/***' --exclude='/prepared.json' " if inputs_only else ''
            subprocess.run(SSH+[HEAD,
                "rsync -aH --partial --append-verify --info=progress2 "
                "--exclude='/range-download/***' --exclude='/xet/***' "
                "--exclude='/hub/.locks/***' --exclude='/hub/**/trees/***' "
                "--exclude='*.incomplete*' --exclude='*.partial' "
                "--exclude='/rank-cache/rank0of2-*' "
                + exclusions +
                "/var/lib/ai/models/deepseek41-1214/ rsync://192.168.100.11:28731/stage/"], check=True)
        finally:
            subprocess.run(SSH+[WORKER, CLEANUP], check=True)
            try:
                receiver.wait(timeout=10)
            except subprocess.TimeoutExpired:
                receiver.terminate()
                receiver.wait(timeout=10)
    print('Private-link copy complete; temporary receiver removed.', flush=True)


if __name__ == '__main__':
    main()
