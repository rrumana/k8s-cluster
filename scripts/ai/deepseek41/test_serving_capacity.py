"""Qualify the patched TensorFold HTTP server offline with scripted model output."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

ENGINE = os.environ.get('TF_TEST_ENGINE')
LIMIT = 131072
WINDOW = 1048576


def build_fake_server(root, binary):
    # Same module graph as the pinned zig/tests/server/build.sh. Only the
    # scripted server is needed here, with no checkpoint CLI, CUDA or weights.
    subprocess.run([
        'zig', 'build-exe', '-lc', '-O', 'ReleaseSafe',
        '--dep', 'server', '--dep', 'engine_api', '-Mroot=zig/tests/server/fake_serve.zig',
        '--dep', 'engine_api', '--dep', 'tokenizer', '--dep', 'template',
        '-Mserver=zig/src/server/root.zig', '--dep', 'lanes',
        '-Mengine_api=zig/src/core/engine_api.zig', '-Mlanes=zig/src/core/lanes/lanes.zig',
        '-Mtokenizer=zig/src/core/tokenizer/tokenizer.zig',
        '-Mtemplate=zig/src/core/template/template.zig', '-femit-bin=' + str(binary),
    ], cwd=root, check=True, timeout=300)


@unittest.skipUnless(ENGINE, 'Set TF_TEST_ENGINE to the patched TensorFold checkout')
class ServingCapacity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(ENGINE).resolve()
        binary = Path(tmp.name) / 'fake_serve'
        build_fake_server(root, binary)
        fixtures = root / 'zig/tests/server/fixtures'
        pieces = json.loads((fixtures / 'vocab.json').read_bytes())['pieces']
        # Force one delta per token. Repeated prefix copies would take tens
        # of GiB per request and would exhaust the fixed allocator.
        tokens = [[256 + pieces.index(' world')]] * LIMIT
        dsml = json.loads((fixtures / 'scripts.json').read_bytes())['dsml_tool']['chunks']
        scripts = Path(tmp.name) / 'scripts.json'
        scripts.write_text(json.dumps({
            'default': {'chunks': tokens},
            'short': {'chunks': tokens[:1]},
            'slow': {'chunks': tokens[:1], 'delay_ms': 1000},
            'tool': {'chunks': [dsml[0], dsml[1][:3]] + tokens[:-64] +
                     [dsml[1][4:], dsml[2], dsml[3]]},
        }, separators=(',', ':')))
        proc = subprocess.Popen([
            binary, 'serve', fixtures, '--port', '0', '--host', '127.0.0.1',
            '--parallel', '4', '--name', 'test', '--max-tokens', '65536',
        ], env=dict(os.environ, TF_FAKE_CONTEXT=str(WINDOW), TF_FAKE_SCRIPTS=str(scripts),
                    TENSORFOLD_PREPARE_FLOOR_GIB='0'),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.addClassCleanup(proc.stdout.close)
        cls.addClassCleanup(proc.wait, timeout=15)
        cls.addClassCleanup(proc.terminate)
        for line in proc.stdout:
            if line.startswith('PORT '):
                cls.url = 'http://127.0.0.1:' + line.split()[1] + '/v1/responses'
                return
        raise RuntimeError('Scripted server failed to start')

    def request(self, script='default', limit=LIMIT, padding=0, stream=True):
        body = dict(model='test', stream=stream, store=False,
                    input=f'@script={script} ' + 'z' * padding, reasoning={'effort': 'none'})
        if limit is not None:
            body['max_output_tokens'] = limit
        if script == 'tool':
            body['tools'] = [dict(type='function', name='lookup', parameters={
                'type': 'object', 'properties': {'query': {'type': 'string'}, 'limit': {'type': 'integer'}}
            })]
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'})
        return urllib.request.urlopen(req, timeout=120)

    def terminal(self, response):
        for line in response:
            if line.startswith(b'data: ') and (b'"response.incomplete"' in line or b'"response.completed"' in line):
                return json.loads(line[6:])['response']
        self.fail('Stream closed without a terminal event')

    def test_output_boundary_and_default(self):
        with self.assertRaises(urllib.error.HTTPError) as refusal:
            self.request(limit=LIMIT+1)
        with refusal.exception as error:
            self.assertEqual(error.code, 400)
        for limit in (None, LIMIT):
            with self.request(limit=limit) as stream:
                result = self.terminal(stream)
            self.assertEqual(result['incomplete_details']['reason'], 'max_output_tokens')
            self.assertEqual(result['usage']['output_tokens'], limit or 65536)
            self.assertEqual(result['output'][0]['content'][0]['text'], ' world' * (limit or 65536))

    def test_rendered_prompt_boundary(self):
        with self.request('short', stream=False) as r:
            overhead = json.load(r)['usage']['input_tokens']
        padding = WINDOW - LIMIT - overhead
        with self.request('short', padding=padding, stream=False) as r:
            self.assertEqual(json.load(r)['usage']['input_tokens'] + LIMIT, WINDOW)
        with self.assertRaises(urllib.error.HTTPError) as refusal:
            self.request('short', padding=padding+1, stream=False)
        with refusal.exception as error:
            self.assertEqual(error.code, 400)
            self.assertIn(b'context_length_exceeded', error.read())

    def test_short_burst_waits_for_capacity(self):
        streams = [self.enterContext(self.request('slow')) for _ in range(4)]
        with self.request('short') as queued:
            self.assertEqual(self.terminal(queued)['status'], 'completed')
        for stream in streams:
            self.assertEqual(self.terminal(stream)['status'], 'completed')

    def test_four_tool_streams_and_backpressure(self):
        # Do not read their large responses until all four slots are occupied.
        streams = [self.enterContext(self.request('tool', padding=200000)) for _ in range(4)]
        with self.assertRaises(urllib.error.HTTPError) as refusal:
            self.request('short')
        with refusal.exception as error:
            self.assertEqual(error.code, 503)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for result in pool.map(self.terminal, streams):
                self.assertEqual(result['status'], 'completed')
                call, = result['output']
                self.assertEqual(json.loads(call['arguments'])['query'], ' world' * (LIMIT - 64))
        with self.request('short') as stream:
            self.assertEqual(self.terminal(stream)['status'], 'completed')


if __name__ == '__main__':
    unittest.main()
