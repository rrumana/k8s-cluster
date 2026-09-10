#!/usr/bin/env python3
"""Small, local-only AI inference smoke test; no token is accepted on argv."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


class SmokeError(RuntimeError):
    """A concise failure that never includes a request body or credentials."""


def local_port_forward(value: str) -> str:
    parsed = urllib.parse.urlparse(value)
    try:
        port = parsed.port
    except ValueError as error:
        raise argparse.ArgumentTypeError("URL has an invalid port") from error
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not port
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        raise argparse.ArgumentTypeError("URL must be an http local port-forward URL with a port")
    return value.rstrip("/")


def request(base: str, path: str, payload: dict | None, api_key: str | None) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode()
        headers["Content-Type"] = "application/json"
    call = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(call, timeout=20) as response:
            raw = response.read()
            # vLLM's successful /health response has an empty body.
            return json.loads(raw) if raw else {}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise SmokeError(f"request failed for {path}: {error.__class__.__name__}") from error


def require_endpoints(role: str, base: str, api_key: str | None) -> None:
    request(base, "/health", None, api_key)
    models = request(base, "/v1/models", None, api_key)
    if not isinstance(models.get("data"), list) or not models["data"]:
        raise SmokeError(f"{role} returned no models")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-base", action="append", type=local_port_forward)
    parser.add_argument("--glm-base", type=local_port_forward)
    parser.add_argument("--embedding-base", type=local_port_forward)
    parser.add_argument("--reranker-base", type=local_port_forward)
    args = parser.parse_args()

    # VLLM_API_KEY may be unset when the service has intentionally disabled
    # auth. It is never interpolated into an error, URL, command, or output.
    api_key = os.environ.get("VLLM_API_KEY")
    if args.check_base:
        if args.glm_base or args.embedding_base or args.reranker_base:
            parser.error("--check-base cannot be combined with --exercise role URLs")
        for base in args.check_base:
            require_endpoints("endpoint", base, api_key)
            print(f"SMOKE_OK {base}")
        return 0
    if not args.glm_base:
        parser.error("--glm-base is required for inference exercise")
    rag_bases = (args.embedding_base, args.reranker_base)
    if any(rag_bases) and not all(rag_bases):
        parser.error("--embedding-base and --reranker-base must be supplied together")
    for role, base in (("glm", args.glm_base),):
        require_endpoints(role, base, api_key)
    if all(rag_bases):
        for role, base in (("embedding", args.embedding_base), ("reranker", args.reranker_base)):
            require_endpoints(role, base, api_key)

    completion = request(
        args.glm_base,
        "/v1/chat/completions",
        {
            "model": "GLM-5.3-Flash",
            "messages": [{"role": "user", "content": "Compute 17 * 23. Return only the integer."}],
            "temperature": 0,
            "max_tokens": 8,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        api_key,
    )
    try:
        content = completion["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise SmokeError("GLM response lacks chat completion content") from error
    if not isinstance(content, str) or re.search(r"(?<!\d)391(?!\d)", content) is None:
        raise SmokeError("GLM deterministic arithmetic assertion failed")

    if not all(rag_bases):
        print("GLM_SMOKE_OK")
        return 0

    embedding = request(
        args.embedding_base,
        "/v1/embeddings",
        {"model": "Qwen3-Embedding-0.6B", "input": "Kubernetes readiness probes gate traffic."},
        api_key,
    )
    try:
        vector = embedding["data"][0]["embedding"]
    except (KeyError, IndexError, TypeError) as error:
        raise SmokeError("embedding response lacks a vector") from error
    if not isinstance(vector, list) or len(vector) != 1024:
        raise SmokeError("embedding dimension assertion failed (expected 1024)")

    ranking = request(
        args.reranker_base,
        "/v1/score",
        {
            "model": "Qwen3-Reranker-0.6B",
            "text_1": "What does a Kubernetes readiness probe control?",
            "text_2": [
                "A readiness probe determines when a Pod can receive Service traffic.",
                "A sourdough starter is fed flour and water before baking bread.",
            ],
        },
        api_key,
    )
    try:
        scores = [item["score"] for item in ranking["data"]]
    except (KeyError, TypeError) as error:
        raise SmokeError("reranker response lacks scores") from error
    if len(scores) != 2 or not all(isinstance(score, (int, float)) for score in scores) or scores[0] <= scores[1]:
        raise SmokeError("reranker relevant-document ranking assertion failed")

    print("INFERENCE_SMOKE_OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeError as error:
        print(f"INFERENCE_SMOKE_FAILED: {error}", file=sys.stderr)
        raise SystemExit(1)
