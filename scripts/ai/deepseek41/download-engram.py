#!/usr/bin/env python3
"""Bounded, resumable HTTP ranges for the two published 1214 Engram shards.

The Hub client caps ordinary HTTP at 50 GB; Xet's reconstruction exceeded the
temporary downloader's memory budget. Each request here is at most 64 MiB and
only eight 1 MiB read buffers are active. Verify published SHA256 before an
atomic installation into the standard HF cache. No inference files are edited.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.extend(glob.glob('/usr/local/lib/python*/dist-packages'))
sys.path.append('/usr/lib/python3/dist-packages')
os.environ.setdefault('HF_HUB_DISABLE_XET', '1')
os.environ.setdefault('USE_TORCH', '0')
os.nice(10)
from huggingface_hub import get_hf_file_metadata, hf_hub_download, hf_hub_url

ROOT = Path('/data/deepseek41-1214')
REPO = 'deepseek-ai/DeepSeek-V4.1-Flash-1214'
REV = '1589ebaad349c28fa53ee02584ff0b48c1728522'
SHARDS = [
    ('model-00047-of-00048.safetensors', 101535150936,
     'd2f2b00b1913d0c508acee1c04051c648ce9dcf4e0328702fc5f0ed4d14dc7bf'),
    ('model-00048-of-00048.safetensors', 101537926640,
     '56f2a0e34e77d02ced3a9a25569283b1836dd0480faeb5c26811d9fdb70e9ead'),
]
CHUNK = 64 * 1024**2


def download(name, size, expected_sha):
    cache = ROOT/'hub/models--deepseek-ai--DeepSeek-V4.1-Flash-1214'
    blob = cache/'blobs'/expected_sha
    view = cache/'snapshots'/REV/name
    blob.parent.mkdir(parents=True, exist_ok=True)
    view.parent.mkdir(parents=True, exist_ok=True)
    if blob.is_file() and blob.stat().st_size == size:
        # Only this helper's successful receipt is accepted as checksum evidence.
        receipt = ROOT/'range-download'/name/'verified.json'
        verified = receipt.is_file() and json.loads(receipt.read_text()).get('sha256') == expected_sha
        if not verified:
            with blob.open('rb') as handle:
                verified = hashlib.file_digest(handle, 'sha256').hexdigest() == expected_sha
            if verified:
                receipt.parent.mkdir(parents=True, exist_ok=True)
                receipt.write_text(json.dumps({'sha256': expected_sha, 'bytes': size}))
        if verified:
            if not view.is_symlink():
                view.symlink_to(os.path.relpath(blob, view.parent))
            return
    parts = ROOT/'range-download'/name
    parts.mkdir(parents=True, exist_ok=True)
    partial = parts/'data.partial'
    descriptor = os.open(partial, os.O_RDWR | os.O_CREAT, 0o644)
    os.ftruncate(descriptor, size)
    metadata = get_hf_file_metadata(hf_hub_url(REPO, name, revision=REV))
    if metadata.size != size or metadata.etag != expected_sha:
        raise RuntimeError('Hub metadata does not match the published shard identity')
    location = metadata.location
    lock = threading.Lock()
    completed_bytes = 0
    started = time.monotonic()

    def part(index):
        nonlocal completed_bytes, location
        start, end = index*CHUNK, min(size, (index+1)*CHUNK)-1
        marker = parts/f'{index:06d}.json'
        if not marker.is_file():
            for attempt in range(6):
                try:
                    request = urllib.request.Request(location, headers={
                        'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'})
                    digest = hashlib.sha256()
                    offset = start
                    with urllib.request.urlopen(request, timeout=120) as response:
                        if response.status != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{size}':
                            raise RuntimeError('server did not return the exact requested range')
                        while block := response.read(min(1024**2, end+1-offset)):
                            written = 0
                            while written < len(block):
                                written += os.pwrite(descriptor, block[written:], offset+written)
                            offset += len(block)
                            digest.update(block)
                            if offset == end+1:
                                break
                    if offset != end+1:
                        raise RuntimeError('incomplete HTTP range')
                    os.fdatasync(descriptor)
                    temporary = marker.with_suffix('.tmp')
                    temporary.write_text(json.dumps({'start': start, 'end': end,
                                                     'sha256': digest.hexdigest()}))
                    temporary.replace(marker)
                    os.posix_fadvise(descriptor, start, end+1-start, os.POSIX_FADV_DONTNEED)
                    break
                except Exception as exc:
                    print(json.dumps({'event': 'range_retry', 'shard': name, 'part': index,
                                      'attempt': attempt+1, 'error_type': type(exc).__name__,
                                      'http_status': getattr(exc, 'code', None)}), flush=True)
                    if attempt == 5:
                        raise RuntimeError(f'range {index} failed after retries') from None
                    if getattr(exc, 'code', None) in (401, 403):
                        with lock:
                            location = get_hf_file_metadata(hf_hub_url(REPO, name, revision=REV)).location
                    time.sleep(min(10, attempt+1))
        with lock:
            completed_bytes += end+1-start
            if index % 16 == 0 or completed_bytes == size:
                print(json.dumps({'event': 'range_progress', 'shard': name,
                                  'bytes': completed_bytes, 'total_bytes': size,
                                  'elapsed_seconds': time.monotonic()-started}), flush=True)

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for future in as_completed([pool.submit(part, i) for i in range((size+CHUNK-1)//CHUNK)]):
                future.result()
    finally:
        os.close(descriptor)
    print(json.dumps({'event': 'checksum_start', 'shard': name}), flush=True)
    with partial.open('rb') as handle:
        actual = hashlib.file_digest(handle, 'sha256').hexdigest()
    if actual != expected_sha:
        raise RuntimeError('Engram SHA256 mismatch: partial file and range markers retained for inspection')
    partial.replace(blob)
    if not view.is_symlink():
        view.symlink_to(os.path.relpath(blob, view.parent))
    (parts/'verified.json').write_text(json.dumps({'sha256': actual, 'bytes': size}))
    print(json.dumps({'event': 'verified', 'shard': name, 'sha256': actual}), flush=True)


def main():
    for name in ['config.json', 'model.safetensors.index.json']:
        hf_hub_download(REPO, name, revision=REV, cache_dir=str(ROOT/'hub'))
    for name, size, digest in SHARDS:
        download(name, size, digest)
    receipt = {'repository': REPO, 'revision': REV, 'method': 'bounded HTTP ranges',
               'sha256_verified': True, 'completed': time.time()}
    path = ROOT/'engram-download-receipt.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(receipt, indent=2)+'\n')
    temporary.replace(path)


if __name__ == '__main__':
    main()
