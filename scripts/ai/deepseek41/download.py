#!/usr/bin/env python3
"""Stage immutable Mia 1214 EXL3 v3 inputs in a separate host-local cache."""
import glob
import json
import os
from pathlib import Path
import sys
import time

# Use HF Hub from the input-tool image without loading serving hooks.
sys.path.extend(glob.glob('/usr/local/lib/python*/dist-packages'))
sys.path.append('/usr/lib/python3/dist-packages')
os.environ.setdefault('HF_HUB_DISABLE_XET', '1')
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
os.environ.setdefault('HF_HUB_DOWNLOAD_TIMEOUT', '120')
os.environ.setdefault('USE_TORCH', '0')
os.nice(10)
from huggingface_hub import snapshot_download

root = Path('/data/deepseek41-1214')
root.mkdir(parents=True, exist_ok=True)
inputs = [
    ('Mia-AiLab/DeepSeek-V4.1-Flash-1214-EXL3-v3-2.9bpw',
     '8aa45ea4118eefed38765e226634c1ea4e34279a', None),
    ('deepseek-ai/DeepSeek-V4.1-Flash-1214',
     '1589ebaad349c28fa53ee02584ff0b48c1728522',
     ['config.json', 'model.safetensors.index.json',
      'model-00047-of-00048.safetensors', 'model-00048-of-00048.safetensors']),
]
receipt = {'started': time.time(), 'snapshots': []}
role = os.environ.get('DEEPSEEK_INPUT_ROLE', 'all')
if role == 'engram':
    helper = Path(__file__).with_name('download-engram.py')
    os.execv(sys.executable, [sys.executable, '-S', str(helper)])
if role != 'all':
    raise SystemExit('DEEPSEEK_INPUT_ROLE must be all or engram')
for repository, revision, allow in inputs:
    if repository == 'deepseek-ai/DeepSeek-V4.1-Flash-1214':
        print(json.dumps({'event': 'waiting_for_verified_engram_ranges'}), flush=True)
        while not (root / 'engram-download-receipt.json').is_file():
            time.sleep(5)
    print(json.dumps({'event': 'download_start', 'repository': repository,
                      'revision': revision}), flush=True)
    snapshot = snapshot_download(repo_id=repository, revision=revision,
                                 cache_dir=str(root / 'hub'),
                                 allow_patterns=allow,
                                 max_workers=int(os.environ.get('HF_DOWNLOAD_WORKERS', '4')))
    receipt['snapshots'].append({'repository': repository, 'revision': revision,
                                  'path': snapshot})
    print(json.dumps({'event': 'download_complete', 'repository': repository,
                      'path': snapshot}), flush=True)
receipt['completed'] = time.time()
receipt_name = 'download-receipt.json'
temporary = root / (receipt_name + '.tmp')
temporary.write_text(json.dumps(receipt, indent=2) + '\n')
temporary.replace(root / receipt_name)
