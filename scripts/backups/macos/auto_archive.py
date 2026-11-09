"""Archive completed Finder backups; remove local data only after full verification."""
from contextlib import nullcontext
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid

from client import environment, restic_args

BASE = Path(__file__).resolve().parent
SOURCE = Path.home() / 'Library/Application Support/MobileSync/Backup'

def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def entries(root, hashes):
    paths = [root]
    for directory, dirs, files in os.walk(root, followlinks=False):
        paths.extend(Path(directory) / name for name in sorted(dirs + files))
    for path in paths:
        before = path.lstat()
        item = {'path': str(path.relative_to(root.parent)), 'mode': stat.S_IMODE(before.st_mode),
                'uid': before.st_uid, 'gid': before.st_gid, 'mtime_ns': before.st_mtime_ns}
        if stat.S_ISDIR(before.st_mode):
            item['type'] = 'directory'
        elif stat.S_ISREG(before.st_mode):
            item.update(type='file', size=before.st_size)
            if hashes:
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                        digest.update(block)
                item['sha256'] = digest.hexdigest()
                after = path.lstat()
                assert (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns), 'Backup changed while hashing'
        else:
            raise RuntimeError('Unexpected symlink or special file in Finder backup; keeping local data')
        yield item

def compare(root, manifest, hashes):
    expected = {x['path']: x for x in map(json.loads, manifest.open())}
    actual = {x['path']: x for x in entries(root, hashes)}
    assert expected.keys() == actual.keys(), 'Backup directory membership differs'
    for path, item in actual.items():
        baseline = expected[path]
        assert all(baseline.get(k) == v for k, v in item.items()), 'Backup content or metadata differs'

def completed(folder, identifiers, quiet_seconds):
    if folder.is_symlink() or not folder.is_dir():
        return False
    if identifiers is None:
        if not re.fullmatch(r'(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40})(?:-\d{8}-\d{6})?', folder.name):
            return False
    elif not any(folder.name == identifier or folder.name.startswith(identifier + '-') for identifier in identifiers):
        return False
    required = [folder / name for name in ['Status.plist', 'Info.plist', 'Manifest.plist', 'Manifest.db']]
    if not all(p.is_file() and not p.is_symlink() for p in required):
        return False
    try:
        status = plistlib.loads(required[0].read_bytes())
        if status.get('SnapshotState') != 'finished':
            return False
        if identifiers is None:
            info = plistlib.loads(required[1].read_bytes())
            if not info.get('Product Type', '').startswith('iPhone'):
                return False
        latest = max(x['mtime_ns'] for x in entries(folder, False)) / 1e9
        return time.time() - latest >= quiet_seconds
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False

def command(args, env, log):
    result = subprocess.run(restic_args(['--json', *args]), env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    with log.open('a') as stream:
        stream.write(result.stdout)
    if result.returncode:
        raise RuntimeError(f'restic {args[0]} exited {result.returncode}; local backup retained')
    return result.stdout

def archive_job(job, supplied_env=None, wired_ip=None):
    jobs = BASE / 'jobs'
    assert job.parent == jobs and not job.is_symlink() and job.resolve() == job
    statefile = job / 'job.json'
    state = json.loads(statefile.read_text())
    assert state['job_id'] == job.name
    source = job / 'Backup'
    assert source.is_dir() and not source.is_symlink()
    detached = source / state['finder_folder']
    assert detached.is_dir() and not detached.is_symlink(), 'Detached Finder backup is missing'
    assert plistlib.loads((detached / 'Status.plist').read_bytes()).get('SnapshotState') == 'finished', 'Detached backup is unfinished'
    manifest = job / 'manifest.jsonl'
    log = job / 'restic.jsonl'
    if not manifest.exists():
        temporary_manifest = manifest.with_suffix('.tmp')
        with temporary_manifest.open('w') as stream:
            for item in entries(source, True):
                stream.write(json.dumps(item) + '\n')
        temporary_manifest.replace(manifest)
    compare(source, manifest, False)
    manifest_items = [json.loads(line) for line in manifest.open()]
    total = sum(item.get('size', 0) for item in manifest_items)
    state.update(state='uploading', logical_file_bytes=total, updated_utc=now())
    write_json(statefile, state)
    context = nullcontext(supplied_env) if supplied_env is not None else environment(wired_ip)
    with context as env:
        tag = 'archive-job-' + job.name
        if not state.get('snapshot_id'):
            found = json.loads(command(['snapshots', '--tag', tag], env, log))
            if not found:
                phone = re.match(r'([0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40})', state['finder_folder'])
                phone_tag = 'phone-' + (phone.group(1) if phone else state['finder_folder'])
                command(['backup', '--host', 'macos-iphone-kaylee', '--tag', 'iphone-kaylee',
                         '--tag', 'finder-auto', '--tag', phone_tag, '--tag', tag,
                         str(source), str(manifest)], env, log)
                found = json.loads(command(['snapshots', '--tag', tag], env, log))
            assert len(found) == 1, 'Cannot uniquely identify the uploaded snapshot'
            state['snapshot_id'] = found[0]['id']
            write_json(statefile, state)
        compare(source, manifest, False)
        command(['check'], env, log)
        restore = job / 'restore'
        if restore.exists():
            assert not restore.is_symlink()
            shutil.rmtree(restore)
        if shutil.disk_usage(job).free < total + 5 * 1024**3:
            raise RuntimeError('Not enough space for a full verification restore; local backup retained')
        restore.mkdir(mode=0o700)
        state.update(state='verifying', updated_utc=now())
        write_json(statefile, state)
        command(['restore', state['snapshot_id'], '--target', str(restore), '--verify'], env, log)
        restored_source = restore / str(source).lstrip('/')
        compare(restored_source, manifest, True)
        restored_manifest = restore / str(manifest).lstrip('/')
        assert manifest.read_bytes() == restored_manifest.read_bytes(), 'Cloud inventory differs'
        compare(source, manifest, True)
        state.update(state='verified', verified_utc=now(), full_restore_compared=True,
                     manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                     files=sum(x['type'] == 'file' for x in manifest_items))
        write_json(statefile, state)
    receipts = BASE / 'receipts'
    receipts.mkdir(mode=0o700, exist_ok=True)
    receipt = receipts / (job.name + '.json')
    write_json(receipt, state)
    # The detached job is the only deletion target; the live Finder directory is untouched.
    assert job.parent == jobs and job.resolve() == job and not job.is_symlink()
    shutil.rmtree(job)
    state.update(state='complete', local_backup_removed=True, completed_utc=now())
    write_json(receipt, state)
    print(json.dumps(state), flush=True)
    return state

def main():
    os.umask(0o077)
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = json.loads((BASE / 'auto-archive-config.json').read_text())
    jobs = BASE / 'jobs'
    jobs.mkdir(mode=0o700, exist_ok=True)
    with (BASE / 'auto-archive.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if not config.get('enabled') and '--status' not in sys.argv:
            return
        candidates = [folder for folder in sorted(SOURCE.iterdir())
                      if completed(folder, config['device_identifiers'], config['quiet_seconds'])] if SOURCE.exists() else []
        if '--status' in sys.argv:
            from keychain import get
            status = {'enabled': config.get('enabled'), 'keychain_accessible': get() is not None,
                              'source_exists': SOURCE.exists(),
                              'source_folders': len(list(SOURCE.iterdir())) if SOURCE.exists() else 0,
                              'completed_candidates': len(candidates), 'pending_jobs': len(list(jobs.iterdir())),
                              'tested_utc': now(), 'worker_pid': os.getpid(), 'parent_pid': os.getppid()}
            write_json(BASE / 'background-access-status.json', status)
            print(json.dumps(status), flush=True)
            return
        wired_ip = None
        ip = subprocess.run(['/usr/sbin/ipconfig', 'getifaddr', 'en7'], capture_output=True, text=True)
        if ip.returncode == 0 and ip.stdout.strip():
            wired_ip = ip.stdout.strip()
        for job in sorted(jobs.iterdir()):
            if not json.loads((BASE / 'auto-archive-config.json').read_text()).get('enabled'):
                return
            archive_job(job, wired_ip=wired_ip)
        for folder in candidates:
            if not json.loads((BASE / 'auto-archive-config.json').read_text()).get('enabled'):
                return
            if not completed(folder, config['device_identifiers'], config['quiet_seconds']):
                continue
            job = jobs / uuid.uuid4().hex
            job.mkdir(mode=0o700)
            (job / 'Backup').mkdir(mode=0o700)
            state = {'job_id': job.name, 'device': 'iphone-kaylee', 'finder_folder': folder.name,
                     'state': 'detached', 'created_utc': now()}
            write_json(job / 'job.json', state)
            try:
                folder.rename(job / 'Backup' / folder.name)
            except BaseException:
                # No data has been detached when rename fails.
                if not any((job / 'Backup').iterdir()):
                    shutil.rmtree(job)
                raise
            archive_job(job, wired_ip=wired_ip)

if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'state': 'failed', 'error': str(error), 'local_backup_retained': True,
                          'time': now()}), flush=True)
        raise
