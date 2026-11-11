#!/usr/bin/env python3
"""Small matched speed benchmark. Native token usage, SSE timings, no accuracy scoring."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
from pathlib import Path
import statistics
import time
from urllib.parse import urlsplit


def make_fixtures():
    cases = []
    prose = (
        'Write a detailed practical guide to debugging intermittent latency in a small '
        'web service. Explain request tracing, queueing, cache misses, database connection '
        'pools, retries, and useful measurements. Use connected prose and concrete examples. '
        'Produce at least 1500 words and continue until interrupted.'
    )
    code = (
        'Write a complete Python module implementing a bounded asynchronous job queue. '
        'Include dataclasses for jobs and results, multiple workers, backpressure, '
        'timeouts, cancellation, retries with exponential backoff, graceful shutdown, '
        'and example usage. Output code only. Implement every component in full and '
        'continue until interrupted.'
    )
    for repeat in range(2):
        for kind, prompt in [('prose', prose), ('code', code)]:
            for concurrency in [1, 4]:
                requests = []
                for stream in range(concurrency):
                    marker = f'speed-20261110-{kind}-r{repeat}-c{concurrency}-s{stream}'
                    requests.append({'messages': [
                        {'role': 'system', 'content': f'Experiment identifier: {marker}. Follow the user instructions.'},
                        {'role': 'user', 'content': prompt}], 'max_tokens': 384})
                cases.append({'id': f'{kind}-r{repeat}-c{concurrency}', 'kind': kind,
                              'concurrency': concurrency, 'requests': requests})
    paragraph = (
        'A small service accepts requests through a reverse proxy and stores records in a database. '
        'Operators compare latency distributions with arrival rates and active connections. '
        'A cache reduces repeated reads, while invalidation and expiry determine how long entries remain useful. '
        'Background workers process queued jobs with bounded concurrency and explicit timeouts. '
        'A deployment changes one component at a time and records request counts, queue depth, and memory use. '
        'When a dependency slows down, retries can increase the load unless backoff and admission limits are used. '
    )
    for size in [4096, 16384, 32768]:
        text = (paragraph * (size // len(paragraph) + 1))[:size]
        cases.append({'id': f'prefill-{size}-bytes', 'kind': 'prefill', 'concurrency': 1,
                      'requests': [{'messages': [
                          {'role': 'system', 'content': f'Experiment identifier: speed-20261110-prefill-{size}.'},
                          {'role': 'user', 'content': text + '\nReply with only the word READY.'}],
                          'max_tokens': 8}]})
    return {'version': 1, 'seed': 1234, 'temperature': 0, 'top_p': 1,
            'thinking': False, 'accuracy_scoring': False, 'cases': cases}


def request(origin, model, fixture, timeout, stop_event=None, on_first=None):
    endpoint = urlsplit(origin)
    body = dict(fixture, model=model, temperature=0, top_p=1, seed=1234,
                stream=True, stream_options={'include_usage': True},
                chat_template_kwargs={'enable_thinking': False})
    headers = {'Content-Type': 'application/json'}
    if os.environ.get('VLLM_API_KEY'):
        headers['Authorization'] = 'Bearer ' + os.environ['VLLM_API_KEY']
    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=timeout)
    started = time.perf_counter()
    first = last = None
    content = reasoning = ''
    usage = server = None
    events = []
    finish_reason = None
    cancelled = False
    request_id = None
    try:
        connection.request('POST', '/v1/chat/completions', json.dumps(body), headers)
        response = connection.getresponse()
        if response.status != 200:
            return {'error': f'HTTP {response.status}', 'body': response.read(2048).decode(errors='replace')}
        for raw in response:
            if time.perf_counter()-started > timeout:
                raise TimeoutError('total request deadline exceeded')
            line = raw.decode('utf-8').strip()
            if not line.startswith('data:'):
                continue
            payload = line[5:].strip()
            if payload == '[DONE]':
                break
            event = json.loads(payload)
            request_id = event.get('id') or request_id
            now = time.perf_counter()
            if event.get('usage'):
                usage = event['usage']
            if event.get('tensorfold'):
                server = event['tensorfold']
            for choice in event.get('choices', []):
                delta = choice.get('delta', {})
                text = delta.get('content') or ''
                thought = delta.get('reasoning_content') or ''
                if text or thought:
                    if first is None and on_first:
                        on_first(now)
                    first = now if first is None else first
                    last = now
                    events.append({'ms': (now-started)*1000, 'content_chars': len(text),
                                   'reasoning_chars': len(thought)})
                content += text
                reasoning += thought
                finish_reason = choice.get('finish_reason') or finish_reason
            if stop_event is not None and stop_event.is_set():
                cancelled = True
                break
        ended = time.perf_counter()
        tokens = (usage or {}).get('completion_tokens')
        decode = (tokens - 1) / (last-first) if tokens and tokens > 1 and last and last > first else None
        return {'usage': usage, 'ttft_ms': (first-started)*1000 if first else None,
                'elapsed_ms': (ended-started)*1000, 'decode_tokens_per_s': decode,
                'started_monotonic': started, 'first_monotonic': first,
                'last_monotonic': last, 'ended_monotonic': ended,
                'finish_reason': finish_reason, 'content': content, 'reasoning': reasoning,
                'events': events, 'tensorfold': server,
                'request_id': request_id, 'intentional_cancellation': cancelled,
                'error': None if first and (usage or cancelled) else 'missing usage or generated tokens'}
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}', 'elapsed_ms': (time.perf_counter()-started)*1000}
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--create-fixtures', action='store_true')
    parser.add_argument('--origin', default='http://127.0.0.1:18000')
    parser.add_argument('--model')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--deadline', type=int, default=540)
    args = parser.parse_args()
    if args.create_fixtures:
        with args.fixtures.open('x') as handle:
            json.dump(make_fixtures(), handle, indent=2)
        return
    if not args.model or not args.output:
        parser.error('--model and --output are required to run')
    if args.output.exists():
        parser.error('output already exists')
    fixture_bytes = args.fixtures.read_bytes()
    fixtures = json.loads(fixture_bytes)
    started = time.monotonic()
    result = {'model': args.model, 'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
              'fixtures_sha256': hashlib.sha256(fixture_bytes).hexdigest(),
              'measurement': 'Client SSE decode estimate using native usage; batch throughput includes prefill.',
              'accuracy_scoring': False, 'batches': []}
    warmup = {'messages': [{'role': 'user', 'content': 'Describe a web service in three sentences.'}], 'max_tokens': 64}
    result['warmup'] = request(args.origin, args.model, warmup, 90)
    if result['warmup'].get('error'):
        args.output.write_text(json.dumps(result, indent=2) + '\n')
        raise SystemExit(result['warmup']['error'])
    for case in fixtures['cases']:
        remaining = args.deadline - (time.monotonic()-started)
        if remaining < 10:
            result['deadline_reached'] = True
            break
        batch_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=case['concurrency']) as pool:
            futures = [pool.submit(request, args.origin, args.model, f, min(180, remaining)) for f in case['requests']]
            streams = [f.result() for f in futures]
        seconds = time.perf_counter()-batch_started
        rates = [r['decode_tokens_per_s'] for r in streams if r.get('decode_tokens_per_s')]
        batch = {k: case[k] for k in ['id', 'kind', 'concurrency']}
        batch.update(streams=streams, elapsed_ms=seconds*1000,
                     median_stream_decode_tokens_per_s=statistics.median(rates) if rates else None,
                     batch_wall_tokens_per_s=sum((r.get('usage') or {}).get('completion_tokens', 0) for r in streams)/seconds)
        if case['kind'] == 'prefill':
            r = streams[0]
            batch['prompt_tokens_over_ttft_per_s'] = ((r.get('usage') or {}).get('prompt_tokens', 0)/(r['ttft_ms']/1000)) if r.get('ttft_ms') else None
        result['batches'].append(batch)
        result['elapsed_seconds'] = time.monotonic()-started
        args.output.write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({k:v for k,v in batch.items() if k != 'streams'}), flush=True)
    print('Saved ' + str(args.output), flush=True)


if __name__ == '__main__':
    main()
