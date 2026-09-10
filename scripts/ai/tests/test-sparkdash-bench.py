#!/usr/bin/env python3
"""Stdlib-only local contract test for the bounded SparkDash benchmark wrapper."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PIN = "b950136dbdf26f0bf3f930379ca0e18ceb5c6e9e"
TOKEN = "test-token-must-not-appear"
requests: list[tuple[str, dict[str, object]]] = []
auth_headers: list[str | None] = []
redirect_hits = 0


class NormalHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        auth_headers.append(self.headers.get("Authorization"))
        if self.path != "/v1/models":
            self.send_error(404)
            return
        payload = json.dumps({"data": [{"id": "fake"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802
        auth_headers.append(self.headers.get("Authorization"))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n')
        self.wfile.write(b'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":10}}\n\n')
        self.wfile.write(b"data: [DONE]\n\n")


class RedirectHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        global redirect_hits
        if self.path == "/capture":
            redirect_hits += 1
            self.send_response(200)
            self.end_headers()
            return
        self.send_response(302)
        self.send_header("Location", "/capture")
        self.end_headers()


def fake_git(directory: Path) -> Path:
    source = directory / "source"
    (source / ".git").mkdir(parents=True)
    binary = directory / "bin"
    binary.mkdir()
    git = binary / "git"
    git.write_text(f'#!/bin/sh\nprintf "%s\\n" "{PIN}"\n')
    git.chmod(0o755)
    return source


def run_wrapper(script: Path, source: Path, output: Path, base_url: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ | {
        "VLLM_API_KEY": TOKEN,
        "VLLM_BASE_URL": base_url,
        "SPARKDASH_AUDIT_CACHE": str(source),
        "SPARKDASH_BENCH_OUT_DIR": str(output),
        "PATH": f"{source.parent / 'bin'}:{os.environ['PATH']}",
    }
    return subprocess.run(
        [str(script), "run", "baseline", "--execute"],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )


def main() -> int:
    script = Path(__file__).resolve().parents[1] / "sparkdash-bench.sh"
    source_text = script.read_text()
    assert 'fetch -q --depth=1 origin "$SPARKDASH_COMMIT"' in source_text
    assert "redirect: 'error'" in source_text
    assert "warm-repeat-prefix-cache" in source_text

    server = ThreadingHTTPServer(("127.0.0.1", 0), NormalHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = fake_git(root)
            output = root / "reports"
            result = run_wrapper(script, source, output, f"http://127.0.0.1:{server.server_port}")
            assert result.returncode == 0, result.stderr
            assert TOKEN not in result.stdout + result.stderr
            assert auth_headers and all(value == f"Bearer {TOKEN}" for value in auth_headers)
            assert all(body["chat_template_kwargs"] == {"enable_thinking": False}
                       for endpoint, body in requests if endpoint == "/v1/chat/completions")
            prefill = [body for endpoint, body in requests if endpoint == "/v1/chat/completions" and body["max_tokens"] == 8]
            assert len(prefill) == 4
            assert prefill[0]["messages"][0]["content"] == prefill[1]["messages"][0]["content"]
            assert prefill[2]["messages"][0]["content"] == prefill[3]["messages"][0]["content"]
            report = json.loads(next(output.glob("*.json")).read_text())
            assert report["target"] == "loopback-only (redacted)"
            assert report["limits"]["request_timeout_ms"] == 300000
            assert report["results"][1]["pass"] == "warm-repeat-prefix-cache"

            redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
            redirect_thread = threading.Thread(target=redirect_server.serve_forever, daemon=True)
            redirect_thread.start()
            try:
                blocked = run_wrapper(script, source, root / "redirect-report", f"http://127.0.0.1:{redirect_server.server_port}")
                assert blocked.returncode != 0
                assert TOKEN not in blocked.stdout + blocked.stderr
                assert redirect_hits == 0, "wrapper followed a redirect"
            finally:
                redirect_server.shutdown()
                redirect_server.server_close()
    finally:
        server.shutdown()
        server.server_close()
    print("test-sparkdash-bench: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
