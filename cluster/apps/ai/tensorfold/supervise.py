#!/usr/bin/env python3
"""Launch a TensorFold rank with a generation barrier and the recipe's host-memory guard."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import time

from pair_barrier import synchronize


class MemoryGuard:
    def __init__(self, floor=2.5, hard=1.0, hold=4):
        self.floor, self.hard, self.hold = floor, hard, hold
        self.since = None
        self.hard_samples = 0

    def sample(self, available, now):
        if available >= self.floor:
            self.since = None
            self.hard_samples = 0
            return False
        self.since = now if self.since is None else self.since
        self.hard_samples = self.hard_samples + 1 if available < self.hard else 0
        return self.hard_samples >= 2 or now-self.since >= self.hold


def shard_fits(context, pool):
    return pool % 4096 == 0 and pool//2 >= ((context+18+2047)//2048)*2048


def available_gib():
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) / 1048576
    raise RuntimeError('MemAvailable is missing')


def roce_gid_index(devices, rank, sysfs=Path('/sys/class/infiniband')):
    # TensorFold accepts one local index for both direct-link rails.
    ports = [sysfs / device / 'ports/1' for device in devices.split(',')]
    addresses = [ipaddress.IPv6Address(f'::ffff:192.168.{subnet}.{10 + rank}')
                 for subnet in (100, 101)]
    if len(ports) != len(addresses):
        raise ValueError('expected two CX7 rails')
    for entry in sorted((ports[0] / 'gids').iterdir(), key=lambda path: int(path.name)):
        index = entry.name
        if all(ipaddress.IPv6Address((port / 'gids' / index).read_text().strip()) == address
               and (port / 'gid_attrs/types' / index).read_text().strip() == 'RoCE v2'
               for port, address in zip(ports, addresses)):
            return index
    raise RuntimeError(f'no common IPv4 RoCE v2 GID index on {devices} for rank {rank}')


def main():
    # PID 1 must also honor termination while it waits at the startup barrier.
    def stop_before_launch(_signum, _frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop_before_launch)
    signal.signal(signal.SIGINT, stop_before_launch)
    # Match the upstream container's per-process limits for registered RDMA memory.
    resource.setrlimit(resource.RLIMIT_MEMLOCK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    resource.setrlimit(resource.RLIMIT_STACK, (67108864, 67108864))
    rank = int(os.environ['NODE_RANK'])
    context = int(os.environ['CONTEXT'])
    pool = int(os.environ['POOL'])
    parallel = int(os.environ['PARALLEL'])
    shard = os.environ.get('KV_SHARD', '0')
    prompt_cache = float(os.environ.get('PROMPT_CACHE_GIB', '0.5'))
    graph_cap = int(os.environ.get('GRAPH_CAP', '128'))
    if not (0 <= rank <= 1 and 1 <= context <= 1048576 and pool >= context
            and pool % 4096 == 0 and 1 <= parallel <= 16):
        raise SystemExit('invalid rank/context/pool/parallel configuration')
    if shard not in ('0', '1') or (shard == '1' and not shard_fits(context, pool)):
        raise SystemExit('KV sharding requires two owner parts that each fit a full context plus round padding')
    if not 0.125 <= prompt_cache <= 4:
        raise SystemExit('prompt cache must be between 0.125 and 4 GiB')
    if not 1 <= graph_cap <= 128:
        raise SystemExit('graph cap must be between 1 and 128')
    data = Path('/data/deepseek41-1214')
    if not (data / 'prepared.json').is_file():
        raise SystemExit('local model preparation receipt is missing')
    prepared = json.loads((data/'prepared.json').read_text())
    if (prepared.get('model_revision') != '8aa45ea4118eefed38765e226634c1ea4e34279a'
            or prepared.get('engram_revision') != '1589ebaad349c28fa53ee02584ff0b48c1728522'
            or prepared.get('kit_revision') != 'abe07c7d509a0199cc7fec15263be2aa52ac652f'):
        raise SystemExit('local inputs do not match the pinned model and kernel kit')
    template = data/'model/chat_template.jinja'
    if hashlib.sha256(template.read_bytes()).hexdigest() != prepared.get('template_sha256'):
        raise SystemExit('local chat template differs from the preparation receipt')
    entry = next(item for item in prepared['rank_files'] if item['rank'] == rank)
    if (data/'rank-cache'/entry['name']).stat().st_size != entry['bytes']:
        raise SystemExit('local rank weight file is incomplete')
    kit = '/data/deepseek41-1214/kit/kit'
    model = '/data/deepseek41-1214/model'
    cache = '/data/deepseek41-1214/rank-cache'
    engram = '/data/deepseek41-1214/engram'
    token_map = '/data/deepseek41-1214/dsv41_token_map.json'
    minimum = float(os.environ.get('MIN_AVAIL_GIB', '112'))
    if available_gib() < minimum:
        raise SystemExit(f'need {minimum} GiB available before load; have {available_gib():.2f}')
    key_file = None
    if rank == 0:
        # Kubernetes projects Secrets as symlinks. TensorFold deliberately accepts
        # only a private regular key file; keep this copy in the container layer.
        key_dir = Path(tempfile.mkdtemp(prefix='tensorfold-auth-'))
        key_file = key_dir/'api.key'
        descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(Path('/auth/VLLM_API_KEY').read_bytes())
    knobs = {k: os.environ[k] for k in ['CONTEXT', 'POOL', 'PARALLEL', 'DRAFTS', 'RDMA', 'PAIR_GENERATION']}
    knobs.update(KV_SHARD=shard, PROMPT_CACHE_GIB=prompt_cache, GRAPH_CAP=graph_cap)
    fingerprint = hashlib.sha256(json.dumps(knobs, sort_keys=True).encode()).hexdigest()
    drafts = os.environ['DRAFTS'] == '1'
    rdma = os.environ['RDMA'] == '1'
    env = os.environ.copy()
    env.update(TF_DS_POOL=str(pool), TF_DS_WINDOW=str(context),
               TF_DS_STREAMS=str(parallel), TF_DS_REPLAY_FLOOR='1',
               TF_DS_RANK_CACHE=cache, TF_DS_KIT=kit,
               TENSORFOLD_CUDA_KERNELS=kit+'/aot', TF_DS_ENGRAM=engram,
               TF_DS_TOKEN_MAP=token_map,
               TF_RDMA_IDLE_S='2', TF_RDMA_NAP_US='500',
               TF_DS_GRAPHS='1', TF_DS_GRAPH_CAP=str(graph_cap), TF_DS_HC_SIDE='1',
               TF_DS_L2_PREFETCH='1', TF_DS_ENGRAM_AIO='1',
               TF_DS_PREFILL_INTERLEAVE_MS='250',
               TF_DS_CONNECT_S='1800', TF_TP_WORLD='2',
               TF_TP_MASTER='192.168.100.10', TF_TP_PORT='29620')
    if shard == '1':
        env.update(TF_DS_KV_SHARD='1', TF_DS_KV_SHARD_CARRY='1',
                   TF_DS_KV_SHARD_TWINS='1', TF_DS_KV_SHARD_CHECK='1024')
    if rdma:
        env['TF_RDMA_DEVICES'] = env['NCCL_IB_HCA']
        index = roce_gid_index(env['TF_RDMA_DEVICES'], rank)
        env.update(TF_RDMA_GID_INDEX=index, NCCL_IB_GID_INDEX=index)
    else:
        env.pop('TF_RDMA_DEVICES', None)
    synchronize(rank, '192.168.100.10', '192.168.100.11', fingerprint,
                timeout=1800, port=25061)
    if rank == 0:
        command = ['tensorfold-native', 'serve', model, '--backend', 'cuda',
                   '--host', '192.168.1.19', '--port', '8888',
                   '--name', 'DeepSeek-V4.1-Flash-1214', '--context', str(context),
                   '--parallel', str(parallel), '--max-tokens', '65536',
                   '--thinking-budget', '32768',
                   '--prompt-cache-gib', str(prompt_cache),
                   '--temperature', '1.0', '--top-p', '0.95', '--top-k', '20',
                   '--thinking', '--reasoning-effort', 'high',
                   '--api-key-file', str(key_file)]
        if not drafts:
            command.append('--no-drafts')
    else:
        command = ['tf-dsv41-lanes', model, cache, '1', '2', '192.168.100.10',
                   '29620', kit, '--engram', engram, '--token-map', token_map,
                   '--pool', str(pool), '--streams', str(parallel),
                   '--drafts', str(int(drafts)), '--graphs', '1', '--graph-cap', str(graph_cap),
                   '--side', '1', '--prefetch', '1', '--aio', '1']
        if rdma:
            command += ['--rdma', env['TF_RDMA_DEVICES']]
    print(json.dumps({'event': 'rank_launch', 'rank': rank, 'settings': knobs,
                      'available_gib': available_gib()}), flush=True)
    child = subprocess.Popen(command, env=env, start_new_session=True)
    stopping = False

    def stop(signum, _frame):
        nonlocal stopping
        stopping = True
        if child.poll() is None:
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    guard = MemoryGuard(floor=float(os.environ.get('MEMGUARD_GIB', '2.5')))
    lowest = available_gib()
    next_report = time.monotonic()+10
    while child.poll() is None:
        free = available_gib()
        now = time.monotonic()
        lowest = min(lowest, free)
        if now >= next_report:
            print(json.dumps({'event': 'host_memory', 'rank': rank,
                              'available_gib': free, 'minimum_available_gib': lowest}), flush=True)
            next_report = now+10
        if guard.sample(free, now):
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            print(json.dumps({'event': 'memory_guard_kill', 'available_gib': free,
                              'rank': rank}), flush=True)
            child.wait()
            raise SystemExit(75)
        time.sleep(0.25)
    raise SystemExit(0 if stopping else child.returncode)


if __name__ == '__main__':
    main()
