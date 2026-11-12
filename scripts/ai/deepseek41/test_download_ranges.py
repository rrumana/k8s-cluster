"""Exercise range integrity and resume without downloading model weights."""
from contextlib import redirect_stdout
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PAYLOAD = bytes(range(256)) * 600
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
REQUESTS = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        start, end = map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers['Range']).groups())
        REQUESTS.append((start, end))
        self.send_response(206)
        self.send_header('Content-Range', f'bytes {start}-{end}/{len(PAYLOAD)}')
        self.send_header('Content-Length', str(end+1-start))
        self.end_headers()
        self.wfile.write(PAYLOAD[start:end+1])


class RangesTest(unittest.TestCase):
    def setUp(self):
        REQUESTS.clear()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.temp = tempfile.TemporaryDirectory()
        metadata = SimpleNamespace(size=len(PAYLOAD), etag=DIGEST,
                                   location=f'http://127.0.0.1:{self.server.server_port}/weights')
        hub = SimpleNamespace(get_hf_file_metadata=lambda _: metadata,
                              hf_hub_download=lambda *a, **k: None,
                              hf_hub_url=lambda *a, **k: 'unused')
        spec = importlib.util.spec_from_file_location('range_helper', Path(__file__).with_name('download-engram.py'))
        self.module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'huggingface_hub': hub}), patch('os.nice'):
            spec.loader.exec_module(self.module)
        self.module.ROOT = Path(self.temp.name)
        self.module.CHUNK = 65536

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_ranges_install_exact_content_and_repeat_without_network(self):
        with redirect_stdout(io.StringIO()):
            self.module.download('weights', len(PAYLOAD), DIGEST)
        blob = self.module.ROOT/'hub/models--deepseek-ai--DeepSeek-V4.1-Flash-1017/blobs'/DIGEST
        self.assertEqual(blob.read_bytes(), PAYLOAD)
        self.assertEqual(sorted(REQUESTS), [(0,65535), (65536,131071), (131072,len(PAYLOAD)-1)])
        count = len(REQUESTS)
        self.module.download('weights', len(PAYLOAD), DIGEST)
        self.assertEqual(len(REQUESTS), count)

    def test_resume_skips_durable_completed_range(self):
        parts = self.module.ROOT/'range-download/weights'
        parts.mkdir(parents=True)
        with (parts/'data.partial').open('wb') as handle:
            handle.write(PAYLOAD[:65536])
            handle.truncate(len(PAYLOAD))
        (parts/'000000.json').write_text(json.dumps({'start':0,'end':65535}))
        with redirect_stdout(io.StringIO()):
            self.module.download('weights', len(PAYLOAD), DIGEST)
        self.assertNotIn((0,65535), REQUESTS)
        self.assertEqual(len(REQUESTS), 2)

    def test_corrupt_resumed_bytes_are_never_published(self):
        parts = self.module.ROOT/'range-download/weights'
        parts.mkdir(parents=True)
        with (parts/'data.partial').open('wb') as handle:
            handle.write(b'x'*65536)
            handle.truncate(len(PAYLOAD))
        (parts/'000000.json').write_text('{}')
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'SHA256 mismatch'):
            self.module.download('weights', len(PAYLOAD), DIGEST)
        blob = self.module.ROOT/'hub/models--deepseek-ai--DeepSeek-V4.1-Flash-1017/blobs'/DIGEST
        self.assertFalse(blob.exists())


if __name__ == '__main__':
    unittest.main()
