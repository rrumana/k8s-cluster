#!/usr/bin/env python3
"""Download a new, pinned MXFP8 drafter; never modify the active BF16 snapshot."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from urllib.request import urlopen

REPO = "local-inference-lab/GLM-5.3-Flash-DFlash2-MXFP8"
REV = "610aa967a92bfeb97e3d848dcb8693553e8b6a55"
WEIGHT_SHA = "c033e03d47c7d5608596c8fc4e9336a1fe086eb781c08fe031be2bdea1614e58"
ROOT = Path("/var/lib/ai/models/GLM-5.3-Flash-DFlash2-MXFP8")
FILES = {"README.md": 4061, "config.json": 1573,
         "conversion_manifest.json": 18715, "hf_quant_config.json": 218,
         "model.safetensors": 1284719240}


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main():
    if not ROOT.parent.is_dir() or shutil.disk_usage(ROOT.parent).free < 3 * 1024**3:
        raise RuntimeError("Existing model root with 3 GiB free required")
    if ROOT.is_symlink():
        raise RuntimeError("Refusing symlink model destination")
    ROOT.mkdir(exist_ok=True)
    ready = ROOT / ".ready"
    if ready.exists():
        if ready.is_symlink() or ready.read_text().strip() != REV:
            raise RuntimeError("Unexpected readiness marker; refusing overwrite")
        for name, size in FILES.items():
            if (ROOT / name).is_symlink() or (ROOT / name).stat().st_size != size:
                raise RuntimeError("Ready snapshot has changed")
        if digest(ROOT / "model.safetensors") != WEIGHT_SHA:
            raise RuntimeError("Ready snapshot weight checksum mismatch")
        print("Already verified", REV, flush=True)
        return
    for name, size in FILES.items():
        destination = ROOT / name
        temporary = ROOT / (name + ".download")
        if destination.is_symlink() or temporary.is_symlink():
            raise RuntimeError("Refusing symlink payload")
        for attempt in range(4):
            try:
                with urlopen(f"https://huggingface.co/{REPO}/resolve/{REV}/{name}", timeout=60) as source, temporary.open("wb") as target:
                    received = 0
                    while chunk := source.read(1024 * 1024):
                        received += len(chunk)
                        if received > size:
                            raise RuntimeError("Response larger than pinned artifact")
                        target.write(chunk)
                if received != size:
                    raise RuntimeError("Incomplete artifact")
                if name == "model.safetensors" and digest(temporary) != WEIGHT_SHA:
                    raise RuntimeError("Weight checksum mismatch")
                if name.endswith(".json"):
                    json.loads(temporary.read_text())
                os.chmod(temporary, 0o644)
                temporary.replace(destination)
                print("Verified", name, size, flush=True)
                break
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
    quant = json.loads((ROOT / "hf_quant_config.json").read_text())
    if (quant.get("quantization") or quant).get("quant_algo") != "MXFP8":
        raise RuntimeError("Not an MXFP8 drafter")
    marker = ROOT / ".ready.new"
    if marker.is_symlink():
        raise RuntimeError("Refusing symlink marker")
    marker.write_text(REV + "\n")
    os.chmod(marker, 0o644)
    marker.replace(ready)
    print("READY", REV, ROOT, flush=True)


if __name__ == "__main__":
    main()
