#!/usr/bin/env python3
"""Download only pinned GLM abliterated o_proj byte ranges.

Derived from MiaAI-Lab's AGPL-3.0 `ablit/fetch_transplant.py` at
1caea9a10b26ae93b88d08e82d1e7abb0dc45a42. See NOTICE and LICENSE.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import time
import urllib.request

DONOR = "dealignai/GLM-5.3-Flash-UNCENSORED-NVFP4"
REVISION = "f75389c0919bd6d3abd4f08c7a0f22545edc95d7"
BASE = f"https://huggingface.co/{DONOR}/resolve/{REVISION}"
LAYERS = range(15, 46)
HIDDEN = 4096
WIDTHS = (8192, 16384)
MAX_JSON = 32 * 1024 * 1024
MAX_TENSOR = 160 * 1024 * 1024
RETRIES = 4


def request(url, token, byte_range=None):
    headers = {"User-Agent": "glm53-pinned-ablit-fetch/1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if byte_range:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)


def read_bounded(response, maximum):
    data = response.read(maximum + 1)
    if len(data) > maximum:
        raise RuntimeError("remote metadata exceeds safety limit")
    return data


def checked_range(url, token, start, end, maximum):
    expected = end - start + 1
    if expected <= 0 or expected > maximum:
        raise RuntimeError(f"unsafe range length {expected}")
    for attempt in range(1, RETRIES + 1):
        try:
            with request(url, token, (start, end)) as response:
                if response.status != 206:
                    raise RuntimeError(f"server ignored byte range (HTTP {response.status})")
                content_range = response.headers.get("Content-Range", "")
                if not content_range.startswith(f"bytes {start}-{end}/"):
                    raise RuntimeError(f"unexpected Content-Range {content_range!r}")
                data = read_bounded(response, expected)
            if len(data) != expected:
                raise RuntimeError(f"short range response: {len(data)}/{expected}")
            return data
        except Exception:
            if attempt == RETRIES:
                raise
            time.sleep(3 * attempt)


def fetch_json(url, token):
    for attempt in range(1, RETRIES + 1):
        try:
            with request(url, token) as response:
                return json.loads(read_bounded(response, MAX_JSON))
        except Exception:
            if attempt == RETRIES:
                raise
            time.sleep(3 * attempt)


def fetch_range(url, token, start, end, destination):
    expected = end - start + 1
    if expected <= 0 or expected > MAX_TENSOR:
        raise RuntimeError(f"unsafe tensor range length {expected}")
    for attempt in range(1, RETRIES + 1):
        destination.unlink(missing_ok=True)
        digest = hashlib.sha256()
        try:
            with request(url, token, (start, end)) as response:
                if response.status != 206:
                    raise RuntimeError(f"server ignored byte range (HTTP {response.status})")
                content_range = response.headers.get("Content-Range", "")
                if not content_range.startswith(f"bytes {start}-{end}/"):
                    raise RuntimeError(f"unexpected Content-Range {content_range!r}")
                count = 0
                with destination.open("xb") as output:
                    while True:
                        chunk = response.read(min(8 * 1024 * 1024, expected - count + 1))
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > expected:
                            raise RuntimeError("range response exceeded expected size")
                        output.write(chunk); digest.update(chunk)
            if count != expected:
                raise RuntimeError(f"short range response: {count}/{expected}")
            return digest.hexdigest()
        except Exception:
            destination.unlink(missing_ok=True)
            if attempt == RETRIES:
                raise
            print(f"  retrying tensor range ({attempt}/{RETRIES})", flush=True)
            time.sleep(3 * attempt)


def atomic_json(path, value):
    temporary = path.with_name(path.name + f".tmp.{os.getpid()}")
    with temporary.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush(); os.fsync(handle.fileno())
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serving-stopped", action="store_true", required=True)
    parser.add_argument("--destination", type=Path, required=True,
                        help="transplant directory, normally MODEL_ROOT/GLM-5.3-Flash-ablit/transplant")
    args = parser.parse_args()
    if args.destination.is_symlink():
        raise SystemExit("destination must not be a symlink")
    root = args.destination.resolve()
    if not root.parent.is_dir() or root == root.parent:
        raise SystemExit("destination parent must already exist")
    root.mkdir(mode=0o755, exist_ok=True)
    marker = root / ".ready"
    if marker.exists():
        if marker.is_symlink() or not marker.is_file() or marker.read_text().strip() != REVISION:
            raise SystemExit("refusing destination with unexpected .ready marker")
        marker.unlink()
    token = os.environ.get("HF_TOKEN", "")
    index = fetch_json(f"{BASE}/model.safetensors.index.json", token)["weight_map"]
    manifest = {"schema": 1, "donor": DONOR, "donor_sha": REVISION,
                "method": "dealign-oproj-transplant", "layers": {}}
    for layer in LAYERS:
        print(f"L{layer}: resolving pinned donor tensor", flush=True)
        key = f"model.language_model.layers.{layer}.self_attn.o_proj.weight"
        shard = index.get(key)
        if not isinstance(shard, str) or "/" in shard or shard.startswith("."):
            raise RuntimeError(f"unsafe/missing shard for L{layer}")
        url = f"{BASE}/{shard}"
        raw = checked_range(url, token, 0, 7, 8)
        if len(raw) != 8:
            raise RuntimeError("short safetensors length header")
        header_len = struct.unpack("<Q", raw)[0]
        if not 2 <= header_len <= MAX_JSON:
            raise RuntimeError(f"unsafe safetensors header length {header_len}")
        header = json.loads(checked_range(url, token, 8, 7 + header_len, header_len))
        meta = header.get(key)
        if not isinstance(meta, dict) or meta.get("dtype") != "BF16":
            raise RuntimeError(f"L{layer}: missing/non-BF16 tensor")
        shape, offsets = meta.get("shape"), meta.get("data_offsets")
        if not (isinstance(shape, list) and len(shape) == 2 and shape[0] == HIDDEN
                and shape[1] in WIDTHS):
            raise RuntimeError(f"L{layer}: unexpected shape {shape!r}")
        if not (isinstance(offsets, list) and len(offsets) == 2
                and all(isinstance(x, int) for x in offsets) and 0 <= offsets[0] < offsets[1]):
            raise RuntimeError(f"L{layer}: invalid offsets")
        nbytes = offsets[1] - offsets[0]
        if nbytes != shape[0] * shape[1] * 2:
            raise RuntimeError(f"L{layer}: BF16 shape/range mismatch")
        output = root / f"L{layer}.bin"
        temporary = root / f".L{layer}.bin.tmp.{os.getpid()}"
        if temporary.exists(): temporary.unlink()
        digest = fetch_range(url, token, 8 + header_len + offsets[0],
                             8 + header_len + offsets[1] - 1, temporary)
        os.replace(temporary, output); output.chmod(0o644)
        print(f"  wrote {nbytes} bytes sha256={digest}", flush=True)
        manifest["layers"][str(layer)] = {"shard": shard, "key": key,
            "dtype": "BF16", "shape": shape, "nbytes": nbytes, "sha256": digest}
    atomic_json(root / "MANIFEST.json", manifest)
    # Import the exact startup validator before declaring the artifact ready.
    validator = Path(__file__).resolve().parents[3] / "cluster/apps/ai/vllm/verify_ablit.py"
    namespace = {"__name__": "verify_ablit"}
    exec(compile(validator.read_bytes(), str(validator), "exec"), namespace)
    namespace["validate"](root, require_ready=False)
    temporary = root / f".ready.tmp.{os.getpid()}"
    temporary.write_text(REVISION + "\n"); temporary.chmod(0o644)
    os.replace(temporary, marker)
    print(f"READY {DONOR}@{REVISION} ({len(manifest['layers'])} tensors)")


if __name__ == "__main__":
    try: main()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
