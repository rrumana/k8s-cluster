#!/usr/bin/env bash
# Integration test using a fake local `hf`; it never contacts Hugging Face.
set -Eeuo pipefail

fake_hf() {
  [[ "$1" == download ]]
  local repository="$2" directory=''
  shift 2
  while (($#)); do
    case "$1" in
      --revision) shift ;;
      --local-dir) directory="$2"; shift ;;
    esac
    shift
  done
  mkdir -p "$directory"
  printf '%s\n' '{"architectures":["Fake"]}' > "$directory/config.json"
  DIRECTORY="$directory" REPOSITORY="$repository" TRUNCATE="${FAKE_TRUNCATE:-0}" python3 - <<'PY'
import json
import os
from pathlib import Path
import struct

root = Path(os.environ['DIRECTORY'])
header = json.dumps({"weight": {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]}}).encode()

def make(name, truncated=False):
    payload = b'\0\0\0\0'
    if truncated:
        payload = payload[:2]
    (root / name).write_bytes(struct.pack('<Q', len(header)) + header + payload)

if os.environ['REPOSITORY'] == 'Mia-AiLab/GLM-5.3-Flash-EXL3-TR3-4bpw':
    make('model-00001-of-00002.safetensors')
    make('model-00002-of-00002.safetensors')
    (root / 'model.safetensors.index.json').write_text(json.dumps({"weight_map": {
        "one": "model-00001-of-00002.safetensors", "two": "model-00002-of-00002.safetensors"}}))
else:
    make('model.safetensors', os.environ['TRUNCATE'] == '1')
PY
}

# The test re-invokes itself through symlinks, avoiding a real CLI or a host
# disk-size dependency.
case "$(basename -- "$0")" in
  hf) fake_hf "$@"; exit 0 ;;
  df)
    printf '%s\n' 'Filesystem 1B-blocks Used Available Use% Mounted on'
    printf '%s\n' 'fake 400000000000 0 400000000000 0% /'
    exit 0
    ;;
esac

test_dir="$(mktemp -d -t ai-download-test.XXXXXX)"
cleanup() { rm -rf -- "$test_dir"; }
trap cleanup EXIT
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
model_root="$test_dir/models"
mkdir -p "$test_dir/bin" "$model_root"
test_script="$(cd -- "$(dirname -- "$0")" && pwd)/$(basename -- "$0")"
ln -s "$test_script" "$test_dir/bin/hf"
ln -s "$test_script" "$test_dir/bin/df"

run_download() {
  PATH="$test_dir/bin:$PATH" MODEL_ROOT="$model_root" HF_TOKEN='token-must-not-appear' \
    "$script_dir/download-models.sh" "$@"
}
assert_file_text() {
  [[ "$(cat "$1")" == "$2" ]] || { printf 'assertion failed: %s\n' "$1" >&2; exit 1; }
}

output="$(run_download --serving-stopped 2>&1)"
[[ "$output" != *'token-must-not-appear'* ]] || { printf '%s\n' 'secret leaked to output' >&2; exit 1; }
assert_file_text "$model_root/GLM-5.3-Flash-EXL3/.ready" '25a44fdbf16862a46b7cc9921142c6c81350af2f'
assert_file_text "$model_root/GLM-5.3-Flash-DFlash2/.ready" 'dc77ff1c99eeb2df044ee3d4f0094eb033fee410'
assert_file_text "$model_root/Qwen3-Embedding-0.6B/.ready" '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
assert_file_text "$model_root/Qwen3-Reranker-0.6B/.ready" 'e61197ed45024b0ed8a2d74b80b4d909f1255473'
[[ "$(stat -c '%a' "$model_root/Qwen3-Embedding-0.6B/model.safetensors")" == 644 ]]

# A corrupt single-file Qwen snapshot must fail and the former ready marker is
# deliberately absent once the replacement attempt starts.
if output="$(FAKE_TRUNCATE=1 run_download --serving-stopped --role embedding 2>&1)"; then
  printf '%s\n' 'truncated single-file safetensors unexpectedly passed' >&2
  exit 1
fi
[[ ! -e "$model_root/Qwen3-Embedding-0.6B/.ready" ]]
[[ "$output" != *'token-must-not-appear'* ]]

# A marker from an unexpected revision guards the directory from replacement.
printf '%s\n' 'unexpected-revision' > "$model_root/Qwen3-Reranker-0.6B/.ready"
if run_download --serving-stopped --role reranker >/dev/null 2>&1; then
  printf '%s\n' 'mismatched marker unexpectedly allowed replacement' >&2
  exit 1
fi
assert_file_text "$model_root/Qwen3-Reranker-0.6B/.ready" 'unexpected-revision'

printf '%s\n' 'test-download-models: PASS'
