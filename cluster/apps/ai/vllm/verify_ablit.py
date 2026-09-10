#!/usr/bin/env python3
"""Fail-closed validation for the pinned GLM-5.3 o_proj transplant."""
import hashlib
import json
import os
from pathlib import Path

DONOR = "dealignai/GLM-5.3-Flash-UNCENSORED-NVFP4"
REVISION = "f75389c0919bd6d3abd4f08c7a0f22545edc95d7"
LAYERS = set(range(15, 46))
HIDDEN = 4096
WIDTHS = (8192, 16384)


def fail(message):
    raise RuntimeError(f"invalid GLM ablit transplant: {message}")


def validate(root, require_ready=True):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        fail(f"not a regular directory: {root}")
    marker = root / ".ready"
    if require_ready and (marker.is_symlink() or not marker.is_file()
                          or marker.read_text().strip() != REVISION):
        fail("missing or mismatched .ready donor revision")
    manifest_path = root / "MANIFEST.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        fail("MANIFEST.json must be a regular non-symlink file")
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        fail(f"unreadable MANIFEST.json: {exc}")
    if manifest.get("schema") != 1 or manifest.get("donor") != DONOR or manifest.get("donor_sha") != REVISION:
        fail("manifest identity/schema mismatch")
    entries = manifest.get("layers")
    if not isinstance(entries, dict) or set(entries) != {str(layer) for layer in LAYERS}:
        fail("manifest must contain exactly layers 15-45")
    for layer in sorted(LAYERS):
        info = entries[str(layer)]
        if not isinstance(info, dict) or info.get("dtype") != "BF16":
            fail(f"L{layer}: expected BF16 metadata")
        shape = info.get("shape")
        if not (isinstance(shape, list) and len(shape) == 2 and shape[0] == HIDDEN
                and shape[1] in WIDTHS):
            fail(f"L{layer}: unexpected shape {shape!r}")
        expected = shape[0] * shape[1] * 2
        if info.get("nbytes") != expected:
            fail(f"L{layer}: nbytes does not match BF16 shape")
        digest = info.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64:
            fail(f"L{layer}: invalid sha256")
        path = root / f"L{layer}.bin"
        if path.is_symlink() or not path.is_file() or path.stat().st_size != expected:
            fail(f"L{layer}: missing, linked, or wrong-sized payload")
        hashed = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                hashed.update(chunk)
        if hashed.hexdigest() != digest:
            fail(f"L{layer}: sha256 mismatch")
    return manifest


if __name__ == "__main__":
    validate(os.environ.get("ABLIT_DIR", "/ablit"))
    print(f"GLM ablit transplant verified: {REVISION}", flush=True)
