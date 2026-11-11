#!/usr/bin/env python3
"""CPU-only, resumable preparation of local TensorFold inputs after downloads finish."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

ROOT = Path('/data/deepseek41')
MODEL_ID = 'Mia-AiLab/DeepSeek-V4.1-Flash-1017-EXL3-EAQ-v1-2.9-bpw'
MODEL_REV = '45ee5d0fd106c94a3d77f721e09cbb2f50e5a16b'
ENGRAM_REV = '1bae0e1088993b9b82de08f59de5be5a34e42170'
KIT_REV = 'abe07c7d509a0199cc7fec15263be2aa52ac652f'


def run(*command):
    print(json.dumps({'event': 'prepare_step', 'command': list(map(str, command))}), flush=True)
    subprocess.run(list(map(str, command)), check=True)


def snapshot(repository, revision):
    return ROOT / 'hub' / ('models--' + repository.replace('/', '--')) / 'snapshots' / revision


def check_tensor_file(path):
    with path.open('rb') as handle:
        length, = struct.unpack('<Q', handle.read(8))
        if not 2 <= length <= 256 * 1024**2:
            raise RuntimeError(f'invalid safetensors header length: {path}')
        header = json.loads(handle.read(length))
    end = max(t['data_offsets'][1] for n, t in header.items() if n != '__metadata__')
    if path.stat().st_size != 8 + length + end:
        raise RuntimeError(f'incomplete safetensors file: {path}')


def main():
    started = time.time()
    if not (ROOT / 'download-receipt.json').is_file():
        raise SystemExit('the complete download receipt is required')
    model = snapshot(MODEL_ID, MODEL_REV)
    engram = snapshot('deepseek-ai/DeepSeek-V4.1-Flash-1017', ENGRAM_REV)
    index = json.loads((model / 'model.safetensors.index.json').read_text())
    for name in sorted(set(index['weight_map'].values())):
        check_tensor_file(model / name)
    for name, size in [('model-00047-of-00048.safetensors', 101535150936),
                       ('model-00048-of-00048.safetensors', 101537926640)]:
        if (engram/name).stat().st_size != size:
            raise RuntimeError(f'wrong Engram shard size: {name}')
        check_tensor_file(engram/name)
    kit = ROOT / 'kit'
    if not (kit / '.git').is_dir():
        run('git', 'init', '-q', kit)
        run('git', '-C', kit, 'remote', 'add', 'origin',
            'https://github.com/bertholomus/deepseek-v4.1-tensorfold-tp2-2xgb10.git')
        run('git', '-C', kit, 'fetch', '-q', '--depth=1', 'origin', KIT_REV)
        run('git', '-C', kit, 'checkout', '-q', '--detach', KIT_REV)
    if subprocess.check_output(['git', '-C', str(kit), 'rev-parse', 'HEAD'], text=True).strip() != KIT_REV:
        raise RuntimeError('kernel kit revision mismatch')
    tools = Path('/opt/tensorfold/tools/inputs')
    kit_data = kit / 'kit'
    if not (kit_data/'rope-plain-cos.f32').exists():
        run(sys.executable, tools/'make_rope.py', model/'config.json', kit_data)
    if not (kit_data/'vision/gate_bias_vl.safetensors').exists():
        run(sys.executable, tools/'make_bias_vl.py', model, kit_data/'vision/gate_bias_vl.safetensors')
    checked = 0
    for line in (kit_data/'MANIFEST').read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        path = kit_data/name
        if not path.is_file():
            raise RuntimeError(f'kernel kit file missing: {name}')
        actual = hashlib.file_digest(path.open('rb'), 'sha256').hexdigest()
        if actual != digest and name != 'vision/gate_bias_vl.safetensors':
            raise RuntimeError(f'kernel kit checksum mismatch: {name}')
        checked += 1
    token_map = ROOT/'dsv41_token_map.json'
    if not token_map.is_file():
        run(sys.executable, tools/'make_token_map.py', model, token_map)
    actual_map = hashlib.file_digest(token_map.open('rb'), 'sha256').hexdigest()
    if actual_map != json.loads((kit_data/'engram.json').read_text())['token_map_sha256']:
        raise RuntimeError('token map differs from the recorded kernel kit fixtures')
    local_engram = ROOT/'engram'
    local_engram.mkdir(exist_ok=True)
    for name in ['config.json', 'model.safetensors.index.json',
                 'model-00047-of-00048.safetensors', 'model-00048-of-00048.safetensors']:
        target = local_engram/name
        if not target.exists():
            os.link((engram/name).resolve(), target)
    view = ROOT/'model'
    view.mkdir(exist_ok=True)
    for path in model.iterdir():
        if path.is_file() and path.name != 'chat_template.jinja':
            target = view/path.name
            if not target.is_symlink():
                target.symlink_to(os.path.relpath(path, view))
    template = view/'chat_template.jinja'
    temporary = view/'chat_template.jinja.tmp'
    temporary.write_bytes(Path('/operator/chat_template.jinja').read_bytes())
    temporary.replace(template)
    cache = ROOT/'rank-cache'
    cache.mkdir(exist_ok=True)
    rank_files = []
    for rank in [0, 1]:
        plan = subprocess.check_output(['tf-dsv41-rank-cache', str(model), str(cache),
                                        str(rank), '2', '--index-only'])
        suffix = hashlib.sha256(plan).hexdigest()[:20]
        target = cache/f'rank{rank}of2-{suffix}.bin'
        if not target.is_file():
            run('tf-dsv41-rank-cache', model, cache, rank, 2)
        if not target.is_file():
            raise RuntimeError(f'rank cache not created: {target}')
        rank_files.append({'rank': rank, 'name': target.name, 'bytes': target.stat().st_size})
    receipt = {'started': started, 'completed': time.time(), 'model': MODEL_ID,
               'model_revision': MODEL_REV, 'engram_revision': ENGRAM_REV,
               'kit_revision': KIT_REV, 'kit_files_checked': checked,
               'token_map_sha256': actual_map, 'rank_files': rank_files}
    temporary = ROOT/'prepared.json.tmp'
    temporary.write_text(json.dumps(receipt, indent=2)+'\n')
    temporary.replace(ROOT/'prepared.json')
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    main()
