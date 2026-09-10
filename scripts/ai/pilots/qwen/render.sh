#!/usr/bin/env bash
# Emits a deployable manifest to stdout; never calls kubectl.
set -Eeuo pipefail
activate=false
[[ "${1:-}" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Usage: $0 sha256:<derived-arm64-image-digest> [--activate]" >&2; exit 2; }
if [[ $# == 2 && "$2" == --activate ]]; then activate=true
elif [[ $# != 1 ]]; then echo "Usage: $0 sha256:<derived-arm64-image-digest> [--activate]" >&2; exit 2
fi
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_DIR="$script_dir" IMAGE_DIGEST="$1" ACTIVATE="$activate" python3 - <<'PY'
import os, pathlib
root = pathlib.Path(os.environ["SCRIPT_DIR"])
manifest = (root / "manifests.yaml").read_text()
launch = (root / "launch.py").read_text().rstrip()
old = '    # Replace this block from launch.py before rendering/applying; see README.md.\n    raise RuntimeError("render manifests.yaml with the exact launch.py")'
manifest = manifest.replace(old, "\n".join("    " + line for line in launch.splitlines()))
manifest = manifest.replace("sha256:PILOT_IMAGE_DIGEST", os.environ["IMAGE_DIGEST"])
if os.environ["ACTIVATE"] == "true":
    manifest = manifest.replace("  replicas: 0\n", "  replicas: 1\n")
print(manifest, end="")
PY
