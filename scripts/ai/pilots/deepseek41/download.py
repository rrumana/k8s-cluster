#!/usr/bin/env python3
"""Stage immutable Mia EAQ v1 inputs in a separate host-local cache."""
import glob
import json
import os
from pathlib import Path
import sys
import time

# The cached vLLM image provides HF Hub. -S avoids its serving sitecustomize.
sys.path.extend(glob.glob('/usr/local/lib/python*/dist-packages'))
os.environ.setdefault('HF_HUB_DISABLE_XET', '1')
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
os.environ.setdefault('HF_HUB_DOWNLOAD_TIMEOUT', '120')
os.environ.setdefault('USE_TORCH', '0')
os.nice(10)
from huggingface_hub import snapshot_download

root = Path('/data/deepseek41')
root.mkdir(parents=True, exist_ok=True)
inputs = [
    ('Mia-AiLab/DeepSeek-V4.1-Flash-1017-EXL3-EAQ-v1-2.9-bpw',
     '45ee5d0fd106c94a3d77f721e09cbb2f50e5a16b', None),
    ('deepseek-ai/DeepSeek-V4.1-Flash-1017',
     '1bae0e1088993b9b82de08f59de5be5a34e42170',
     ['config.json', 'model.safetensors.index.json',
      'model-00047-of-00048.safetensors', 'model-00048-of-00048.safetensors']),
]
receipt = {'started': time.time(), 'snapshots': []}
role = os.environ.get('DEEPSEEK_INPUT_ROLE', 'all')
if role not in ('all', 'engram'):
    raise SystemExit('DEEPSEEK_INPUT_ROLE must be all or engram')
if role == 'engram':
    inputs = inputs[1:]
for repository, revision, allow in inputs:
    if repository == 'deepseek-ai/DeepSeek-V4.1-Flash-1017' and role == 'all':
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
receipt_name = 'download-receipt.json' if role == 'all' else 'engram-download-receipt.json'
temporary = root / (receipt_name + '.tmp')
temporary.write_text(json.dumps(receipt, indent=2) + '\n')
temporary.replace(root / receipt_name)
