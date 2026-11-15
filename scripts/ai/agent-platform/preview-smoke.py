#!/usr/bin/env python3
"""Exercise the preview API. Creates one bounded research run and deletes its test memory.

Requires kubectl access to port-forward the API and read its bridge Secret. This
checks the API's bridge/owner authorization, not Open WebUI's user login.
"""
import argparse
import base64
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

API = "/api/agent-platform/v1"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

OWNER = "c582b58e-fc7d-446e-9a18-7c75d97c8801"


def secret(namespace, name, key):
    try:
        result = subprocess.run(
            ["kubectl", "-n", namespace, "get", "secret", name, "-o", "json"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
        )
        token = base64.b64decode(json.loads(result.stdout)["data"][key], validate=True).decode()
        if len(token.encode()) < 32:
            raise ValueError("invalid token length")
        return token
    except (subprocess.SubprocessError, KeyError, ValueError, UnicodeError) as exc:
        raise RuntimeError("could not read the configured bridge credential") from exc


def request(opener, base, method, path, token=None, owner=None, payload=None, key=None):
    headers = {}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if owner is not None:
        headers["X-Agent-Owner"] = owner
    if key:
        headers["Idempotency-Key"] = key
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=15) as response:
            body = response.read(1_048_577)
            if len(body) > 1_048_576:
                raise RuntimeError("API response exceeded the size limit")
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("API request failed") from exc


def expect(status, allowed, action):
    if status not in allowed:
        raise RuntimeError(f"{action} returned HTTP {status}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="agent-platform")
    parser.add_argument("--service", default="agent-platform-api")
    parser.add_argument("--secret", default="agent-platform-api")
    parser.add_argument("--secret-key", default="BRIDGE_TOKEN")
    parser.add_argument("--owner", default=OWNER)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 3600:
        raise RuntimeError("timeout must be between 1 and 3600 seconds")
    token = secret(args.namespace, args.secret, args.secret_key)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen(
        ["kubectl", "-n", args.namespace, "port-forward", "--address", "127.0.0.1", "service/" + args.service, f"{port}:8080"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    base = f"http://127.0.0.1:{port}"
    run_id = None
    memory_id = None
    memory_deleted = False
    try:
        ready_deadline = time.monotonic() + 20
        while True:
            if proc.poll() is not None:
                raise RuntimeError("API port-forward exited before becoming ready")
            try:
                status, _ = request(opener, base, "GET", "/readyz")
                if status in (200, 204):
                    break
            except RuntimeError:
                pass
            if time.monotonic() >= ready_deadline:
                raise RuntimeError("API did not become ready within 20 seconds")
            time.sleep(0.2)
        status, _ = request(opener, base, "GET", API + "/runs")
        expect(status, {401}, "missing-credential check")
        status, _ = request(opener, base, "GET", API + "/runs", token, "invalid-owner")
        expect(status, {401}, "wrong-owner check")
        status, _ = request(opener, base, "GET", API + "/runs", "not-the-bridge-token", args.owner)
        expect(status, {401}, "wrong-credential check")
        status, capabilities = request(opener, base, "GET", API + "/capabilities", token, args.owner)
        expect(status, {200}, "capabilities")
        mode = capabilities.get("research_mode")
        if mode not in ("synthetic", "unverified"):
            raise RuntimeError("research mode is not enabled")
        status, record = request(opener, base, "POST", API + "/runs", token, args.owner,
                                 {"kind": "research", "brief": "Owner preview check: in one short research task, explain what Temporal workflow replay means using only official Temporal documentation. Keep the answer under 200 words and state uncertainty.",
                                  "profile": {"fanout": 1, "budget_seconds": 600, "review_cycles": 2}}, str(uuid.uuid4()))
        expect(status, {201}, "run creation")
        run_id = str(uuid.UUID(record["id"]))
        print(f"run {run_id}: queued", flush=True)
        deadline = time.monotonic() + args.timeout
        while True:
            status, record = request(opener, base, "GET", API + "/runs/" + run_id, token, args.owner)
            expect(status, {200}, "run status")
            state = record["state"]
            if state["status"] == "completed":
                break
            if state["status"] in ("failed", "cancelled", "uncertain"):
                raise RuntimeError("run entered " + state["status"])
            if time.monotonic() >= deadline:
                raise RuntimeError("run did not complete before timeout")
            time.sleep(2)
        artifact_id = str(uuid.UUID(state["artifact_id"]))
        status, artifact = request(opener, base, "GET", API + "/artifacts/" + artifact_id, token, args.owner)
        expect(status, {200}, "report read")
        if artifact.get("kind") != "report" or artifact.get("test_only") is not (mode == "synthetic") or artifact.get("run_id") != run_id:
            raise RuntimeError("report mode did not match the advertised capability")
        memory_payload = {"content": "Temporary preview smoke test memory", "scope": "private",
                          "provenance": {"source": "preview-smoke", "run_id": run_id}}
        memory_key = str(uuid.uuid4())
        try:
            status, memory = request(opener, base, "POST", API + "/memories", token, args.owner, memory_payload, memory_key)
        except RuntimeError:
            # The first response may have been lost after commit. Reuse the key to
            # recover the same memory ID and remove it instead of creating another.
            try:
                status, memory = request(opener, base, "POST", API + "/memories", token, args.owner, memory_payload, memory_key)
            except RuntimeError as exc:
                raise RuntimeError("memory creation outcome is unknown; cleanup could not be verified") from exc
        expect(status, {200, 201}, "memory creation")
        memory_id = str(uuid.UUID(memory["id"]))
        status, _ = request(opener, base, "POST", API + "/memories/" + memory_id + "/confirm", token, args.owner, key=str(uuid.uuid4()))
        expect(status, {204}, "memory confirmation")
        status, memories = request(opener, base, "GET", API + "/memories", token, args.owner)
        expect(status, {200}, "memory read")
        if not any(m.get("id") == memory_id and m.get("confirmed") is True for m in memories):
            raise RuntimeError("confirmed test memory was not visible")
        status, _ = request(opener, base, "DELETE", API + "/memories/" + memory_id, token, args.owner, key=str(uuid.uuid4()))
        expect(status, {204}, "memory deletion")
        status, memories = request(opener, base, "GET", API + "/memories", token, args.owner)
        expect(status, {200}, "memory deletion verification")
        if any(m.get("id") == memory_id for m in memories):
            raise RuntimeError("test memory remains visible after deletion")
        memory_deleted = True
        print(f"run {run_id}: completed ({mode} report); authorization and memory checks passed")
    finally:
        if memory_id and not memory_deleted:
            try:
                status, _ = request(opener, base, "DELETE", API + "/memories/" + memory_id, token, args.owner, key=str(uuid.uuid4()))
                if status != 204:
                    print("test memory cleanup failed", file=sys.stderr)
            except Exception:
                print("test memory cleanup failed", file=sys.stderr)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"preview smoke failed: {exc}", file=sys.stderr)
        sys.exit(1)
    except (KeyError, TypeError, ValueError, OSError):
        print("preview smoke failed: invalid response or local process error", file=sys.stderr)
        sys.exit(1)
