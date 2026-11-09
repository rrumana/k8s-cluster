"""Exercise the actual archive/delete gate with synthetic data and local restic."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time
import uuid

import auto_archive as archive
from client import fetch, restic_args

os.umask(0o077)
with tempfile.TemporaryDirectory(prefix='iphone-archive-test-') as temporary:
    base = Path(temporary).resolve()
    archive.BASE = base
    (base / 'jobs').mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(('AWS_', 'RESTIC_'))}
    env.update(RESTIC_REPOSITORY=str(base / 'repository'), RESTIC_PASSWORD=uuid.uuid4().hex,
               RESTIC_CACHE_DIR=str(base / 'cache'))
    subprocess.run(restic_args(['init']), env=env, capture_output=True, check=True)

    def job(identifier):
        root = base / 'jobs' / uuid.uuid4().hex
        source = root / 'Backup' / identifier
        source.mkdir(parents=True)
        for name, data in [('Status.plist', {'SnapshotState': 'finished'}),
                           ('Info.plist', {'Product Type': 'SyntheticFixture'}),
                           ('Manifest.plist', {'IsEncrypted': True})]:
            (source / name).write_bytes(plistlib.dumps(data))
        (source / 'Manifest.db').write_bytes(os.urandom(128 * 1024))
        old = time.time() - 1200
        for item in [*source.iterdir(), source]:
            os.utime(item, (old, old))
        (root / 'job.json').write_text(json.dumps({'job_id': root.name, 'finder_folder': identifier}))
        return root, source

    first, source = job('00008120-000E18110104201E')
    assert archive.completed(source, ['00008120-000E18110104201E'], 600)
    assert not archive.completed(source, ['different-phone'], 600)
    assert not archive.completed(source, None, 600)
    info = source / 'Info.plist'
    info.write_bytes(plistlib.dumps({'Product Type': 'iPhone-TestFixture'}))
    old = time.time() - 1200
    os.utime(info, (old, old))
    assert archive.completed(source, None, 600)
    assert not archive.completed(source, ['00008120-000E18110104201E'], 1800)
    (source / 'Status.plist').write_bytes(plistlib.dumps({'SnapshotState': 'uploading'}))
    assert not archive.completed(source, ['00008120-000E18110104201E'], 0)
    (source / 'Status.plist').write_bytes(plistlib.dumps({'SnapshotState': 'finished'}))
    result = archive.archive_job(first, supplied_env=env)
    assert result['full_restore_compared'] and result['local_backup_removed'] and not first.exists()
    receipt = json.loads((base / 'receipts' / (first.name + '.json')).read_text())
    assert receipt['state'] == 'complete' and len(receipt['snapshot_id']) == 64
    retrieval = base / 'retrieval'
    assert fetch([receipt['snapshot_id'], str(retrieval)], env) == 0
    assert (retrieval / '00008120-000E18110104201E' / 'Manifest.db').stat().st_size == 128 * 1024
    try:
        fetch([receipt['snapshot_id'], str(retrieval)], env)
    except SystemExit:
        pass
    else:
        raise AssertionError('Fetch accepted a nonempty restore target')

    second, source = job('00008120-000E18110104201E')
    original_command = archive.command
    def corrupt_restore(args, environment, log):
        output = original_command(args, environment, log)
        if args[0] == 'restore':
            restored = second / 'restore' / str(source / 'Manifest.db').lstrip('/')
            restored.write_bytes(b'corrupted synthetic restore')
        return output
    archive.command = corrupt_restore
    try:
        archive.archive_job(second, supplied_env=env)
    except AssertionError:
        assert source.is_dir() and (source / 'Manifest.db').stat().st_size == 128 * 1024
        assert not (base / 'receipts' / (second.name + '.json')).exists()
    else:
        raise AssertionError('Corrupt restore did not stop source deletion')
print('PASS: completed/unfinished/identity/quiet gates; real backup + full restore + deletion; corrupt restore retains source.')
