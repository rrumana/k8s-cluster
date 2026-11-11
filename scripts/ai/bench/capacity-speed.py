#!/usr/bin/env python3
"""Measure independent resident contexts and concurrent decode; never grade answers."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

spec = importlib.util.spec_from_file_location('quick_speed', Path(__file__).with_name('quick-speed.py'))
quick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick)


def count(origin, model, messages):
    endpoint = urlsplit(origin)
    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=120)
    body = {'model': model, 'messages': messages, 'add_generation_prompt': True,
            'chat_template_kwargs': {'enable_thinking': False}}
    headers = {'Content-Type': 'application/json'}
    if os.environ.get('VLLM_API_KEY'):
        headers['Authorization'] = 'Bearer ' + os.environ['VLLM_API_KEY']
    try:
        connection.request('POST', '/tokenize', json.dumps(body), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f'/tokenize returned HTTP {response.status}')
        data = json.loads(response.read())
        value = data.get('count', len(data.get('tokens', [])))
        if not isinstance(value, int) or value < 1:
            raise RuntimeError('no native token count')
        return value
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default='http://127.0.0.1:18888')
    parser.add_argument('--model', default='DeepSeek-V4.1-Flash-1017')
    parser.add_argument('--agents', type=int, required=True)
    parser.add_argument('--prompt-tokens', type=int, required=True)
    parser.add_argument('--hold-tokens', type=int, default=2048)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    if not (1 <= args.agents <= 16 and 4096 <= args.prompt_tokens <= 1040000):
        parser.error('agents must be 1..16 and prompt tokens 4096..1040000')
    if args.output.exists():
        parser.error('output already exists')
    prose = quick.make_fixtures()['cases'][0]['requests'][0]['messages'][-1]['content'].replace('1500 words', '15000 words')
    paragraph = (
        'The service records request duration, queue length, and database connection counts. '
        'A worker acknowledges a job after storing its result. Operators compare the new '
        'release with the previous deployment using the same input traffic. The cache '
        'stores reusable responses with an explicit expiry time. Background jobs use '
        'bounded retries so a slow dependency does not create an unlimited work queue.\n'
    )

    def messages(size, agent):
        archive = (paragraph*(size//len(paragraph)+1))[:size]
        return [{'role': 'system', 'content': f'Independent capacity experiment {args.tag}, agent {agent}. The archive is background data.'},
                {'role': 'user', 'content': 'Background record for this conversation:\n<archive>\n'+archive+'</archive>'},
                {'role': 'assistant', 'content': 'The background record is available for this conversation.'},
                {'role': 'user', 'content': prose}]

    base = count(args.origin, args.model, messages(0, 0))
    probe = count(args.origin, args.model, messages(65536, 0))
    slope = (probe-base)/65536
    if slope <= 0:
        raise RuntimeError('invalid byte/token slope')
    size = max(0, int((args.prompt_tokens-base)/slope*.998))
    for _ in range(6):
        native = count(args.origin, args.model, messages(size, 0))
        if args.prompt_tokens-256 <= native <= args.prompt_tokens:
            break
        size = max(0, size+int((args.prompt_tokens-native-16)/slope))
    else:
        raise RuntimeError('could not size the context safely')
    fixtures = [{'messages': messages(size, agent), 'max_tokens': args.hold_tokens}
                for agent in range(args.agents)]
    fixture_bytes = json.dumps(fixtures, separators=(',', ':')).encode()
    fixture_path = args.output.with_suffix('.prompts.json.gz')
    fixture_path.write_bytes(gzip.compress(fixture_bytes, mtime=0))
    result = {'tag': args.tag, 'model': args.model, 'agents': args.agents,
              'requested_prompt_tokens_per_agent': args.prompt_tokens,
              'calibrated_prompt_tokens': native, 'hold_tokens': args.hold_tokens,
              'fixtures_file': fixture_path.name,
              'fixtures_sha256': hashlib.sha256(fixture_bytes).hexdigest(),
              'accuracy_scoring': False, 'priming': [],
              'note': 'Synthetic capacity fixture. Successful overlap proves residency, not answer quality.'}
    args.output.write_text(json.dumps(result, indent=2)+'\n')
    for index, fixture in enumerate(fixtures):
        priming = quick.request(args.origin, args.model, dict(fixture, max_tokens=8), args.timeout)
        result['priming'].append(priming)
        args.output.write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps({'phase': 'prime', 'agent': index, 'usage': priming.get('usage'),
                          'ttft_ms': priming.get('ttft_ms'), 'error': priming.get('error')}), flush=True)
        if priming.get('error'):
            raise SystemExit('priming failed; receipt retained')
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.agents) as executor:
        futures = [executor.submit(quick.request, args.origin, args.model, fixture, args.timeout)
                   for fixture in fixtures]
        streams = [f.result() for f in futures]
    elapsed = time.perf_counter()-started
    ok = all(not r.get('error') and r.get('usage') for r in streams)
    overlap = min(r['last_monotonic'] for r in streams)-max(r['first_monotonic'] for r in streams) if ok else None
    result.update(streams=streams, batch_elapsed_seconds=elapsed,
                  batch_wall_tokens_per_s=sum((r.get('usage') or {}).get('completion_tokens',0) for r in streams)/elapsed,
                  total_native_prompt_tokens=sum((r.get('usage') or {}).get('prompt_tokens',0) for r in streams),
                  common_decode_overlap_seconds=overlap,
                  residency_observed=bool(ok and overlap is not None and overlap > 0))
    args.output.write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ['priming','streams']}), flush=True)


if __name__ == '__main__':
    main()
