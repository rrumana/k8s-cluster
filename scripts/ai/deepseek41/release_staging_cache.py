#!/usr/bin/env python3
"""Release clean cache pages for this new checkpoint only, before GPU serving starts."""
import os
from pathlib import Path
import stat
import sys

if sys.argv[1:] != ['--serving-stopped']:
    raise SystemExit('Usage: release_staging_cache.py --serving-stopped')
root = Path('/var/lib/ai/models/deepseek41-1214')
if not root.is_dir() or root.is_symlink():
    raise SystemExit('expected the dedicated, real new-model directory')
seen = set()
files = 0
total = 0
for path in root.rglob('*'):
    if not (path.suffix == '.safetensors' or path.name.startswith('rank') and path.suffix == '.bin'):
        continue
    target = path.resolve()
    if not target.is_relative_to(root):
        continue
    item = target.stat()
    if not stat.S_ISREG(item.st_mode) or (item.st_dev, item.st_ino) in seen:
        continue
    seen.add((item.st_dev, item.st_ino))
    with target.open('rb') as handle:
        os.fsync(handle.fileno())
        os.posix_fadvise(handle.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    files += 1
    total += item.st_size
print({'files_advised': files, 'file_bytes': total})
