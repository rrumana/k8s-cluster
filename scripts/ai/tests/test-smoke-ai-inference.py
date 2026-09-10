#!/usr/bin/env python3
"""Stdlib-only contract test for the local inference exercise client."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


TOKEN = "test-token-must-not-appear"
headers_seen: list[str | None] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        pass

    def respond(self, payload: object) -> None:
        encoded = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:  # noqa: N802
        headers_seen.append(self.headers.get("Authorization"))
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/v1/models":
            self.respond({"data": [{"id": "fake"}]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        headers_seen.append(self.headers.get("Authorization"))
        _ = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/chat/completions":
            self.respond({"choices": [{"message": {"content": "391"}}]})
        elif self.path == "/v1/embeddings":
            self.respond({"data": [{"embedding": [0.0] * 1024}]})
        elif self.path == "/v1/score":
            self.respond({"data": [{"score": 0.9}, {"score": 0.1}]})
        else:
            self.send_error(404)


def main() -> int:
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Handler) for _ in range(3)]
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    try:
        script = Path(__file__).resolve().parents[1] / "smoke-ai-inference.py"
        urls = [f"http://127.0.0.1:{server.server_port}" for server in servers]
        environment = os.environ | {"VLLM_API_KEY": TOKEN}
        result = subprocess.run(
            [sys.executable, str(script), "--glm-base", urls[0], "--embedding-base", urls[1], "--reranker-base", urls[2]],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "INFERENCE_SMOKE_OK" in result.stdout
        assert TOKEN not in result.stdout + result.stderr
        assert headers_seen and all(header == f"Bearer {TOKEN}" for header in headers_seen)

        headers_seen.clear()
        glm_only = subprocess.run(
            [str(Path(__file__).resolve().parents[1] / "smoke-ai-endpoints.sh"), "--exercise", "--glm-base", urls[0]],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert glm_only.returncode == 0, glm_only.stderr
        assert "GLM_SMOKE_OK" in glm_only.stdout
        assert "INFERENCE_SMOKE_OK" not in glm_only.stdout
        assert TOKEN not in glm_only.stdout + glm_only.stderr
        assert headers_seen and all(header == f"Bearer {TOKEN}" for header in headers_seen)

        partial_rag = subprocess.run(
            [str(Path(__file__).resolve().parents[1] / "smoke-ai-endpoints.sh"), "--exercise", "--glm-base", urls[0], "--embedding-base", urls[1]],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert partial_rag.returncode != 0
        assert "INFERENCE_SMOKE_OK" not in partial_rag.stdout

        headers_seen.clear()
        normal = subprocess.run(
            [str(Path(__file__).resolve().parents[1] / "smoke-ai-endpoints.sh"), "--base-url", urls[0]],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert normal.returncode == 0, normal.stderr
        assert "SMOKE_OK" in normal.stdout
        assert TOKEN not in normal.stdout + normal.stderr
        assert headers_seen and all(header == f"Bearer {TOKEN}" for header in headers_seen)

        # Userinfo is rejected before the helper opens a connection or sends auth.
        headers_seen.clear()
        hostile = subprocess.run(
            [str(Path(__file__).resolve().parents[1] / "smoke-ai-endpoints.sh"), "--base-url", "http://token@127.0.0.1:12345"],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert hostile.returncode != 0
        assert TOKEN not in hostile.stdout + hostile.stderr
        assert not headers_seen
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
    print("test-smoke-ai-inference: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
