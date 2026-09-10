#!/usr/bin/env bash
# Download exact model snapshots.  HF_TOKEN is consumed only from the process
# environment by the Hugging Face CLI; it is never printed or passed as an arg.
set -Eeuo pipefail
# Model weights are not credentials. The eventual runtime can be a non-root
# UID, so snapshots must be readable/traversable after a successful download.
umask 022

readonly MODEL_ROOT="${MODEL_ROOT:-/var/lib/ai/models}"
readonly GLM_REPOSITORY='Mia-AiLab/GLM-5.3-Flash-EXL3-TR3-4bpw'
readonly GLM_REVISION='25a44fdbf16862a46b7cc9921142c6c81350af2f'
readonly DRAFT_REPOSITORY='incoai/GLM-5.3-Flash-DFlash2'
readonly DRAFT_REVISION='dc77ff1c99eeb2df044ee3d4f0094eb033fee410'
readonly EMBEDDING_REPOSITORY='Qwen/Qwen3-Embedding-0.6B'
readonly EMBEDDING_REVISION='97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
readonly RERANKER_REPOSITORY='Qwen/Qwen3-Reranker-0.6B'
readonly RERANKER_REVISION='e61197ed45024b0ed8a2d74b80b4d909f1255473'

usage() {
  cat <<'USAGE'
Usage: download-models.sh --serving-stopped [--role glm|draft|embedding|reranker|all]...

Downloads all four pinned snapshots by default into /var/lib/ai/models. A
role may be selected for a host with a limited serving role; initial TP2 setup
normally downloads GLM on both spark-1 and spark-2. Set HF_TOKEN in the
environment for gated/authenticated downloads; the token is never logged.

--serving-stopped is mandatory because the exact existing .ready marker is
removed before files can change. A deployment must require the matching marker
before startup; an interrupted download therefore leaves the model unready.
USAGE
}

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

declare -a roles=()
serving_stopped=false
while (($#)); do
  case "$1" in
    --serving-stopped) serving_stopped=true ;;
    --role)
      (($# >= 2)) || die '--role requires a value'
      case "$2" in glm|draft|embedding|reranker|all) roles+=("$2") ;; *) die "unknown role: $2" ;; esac
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done
((${#roles[@]})) || roles=(all)
"$serving_stopped" || die 'refusing to change model files without --serving-stopped'

command -v hf >/dev/null || die 'the Hugging Face CLI command (hf) is required'
[[ -d "$MODEL_ROOT" ]] || die "$MODEL_ROOT must already exist (do not create it implicitly)"
[[ -w "$MODEL_ROOT" ]] || die "$MODEL_ROOT is not writable by the current user"

declare -A selected=()
for role in "${roles[@]}"; do
  if [[ "$role" == all ]]; then
    selected[glm]=1; selected[draft]=1; selected[embedding]=1; selected[reranker]=1
  else
    selected["$role"]=1
  fi
done

available_bytes="$(df -PB1 "$MODEL_ROOT" | awk 'NR==2 {print $4}')"
if [[ -n "${selected[glm]:-}" ]] && (( available_bytes < 190 * 1024 * 1024 * 1024 )); then
  die "less than 190 GiB free at $MODEL_ROOT; the approximately 164 GiB GLM checkpoint needs conservative staging headroom"
fi

verify_snapshot() {
  local directory="$1" revision="$2" require_weights="$3"
  DIRECTORY="$directory" REVISION="$revision" REQUIRE_WEIGHTS="$require_weights" python3 - <<'PY'
import json
import os
import pathlib
import struct
import sys

root = pathlib.Path(os.environ['DIRECTORY'])
revision = os.environ['REVISION']
require_weights = os.environ['REQUIRE_WEIGHTS'] == '1'

config = root / 'config.json'
if not config.is_file():
    raise SystemExit(f'missing required config: {config}')
try:
    with config.open(encoding='utf-8') as handle:
        json.load(handle)
except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
    raise SystemExit(f'unreadable JSON config {config}: {exc}') from exc

indexes = sorted(root.glob('*.safetensors.index.json'))
weight_files = set()
for index in indexes:
    try:
        with index.open(encoding='utf-8') as handle:
            weight_map = json.load(handle)['weight_map']
        weight_files.update(weight_map.values())
    except (OSError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f'invalid safetensors index {index}: {exc}') from exc
# Smaller checkpoints such as Qwen3 0.6B ship a standalone model.safetensors
# instead of an index. Indexed checkpoints must use exactly the index entries.
if not indexes:
    weight_files.update(path.name for path in root.glob('*.safetensors'))
if require_weights and not weight_files:
    raise SystemExit(f'no safetensors weights found under {root}')
for relative_name in sorted(weight_files):
    relative_path = pathlib.PurePosixPath(relative_name)
    if relative_path.is_absolute() or '..' in relative_path.parts:
        raise SystemExit(f'unsafe shard path in index: {relative_name}')
    shard = root / relative_name
    try:
        with shard.open('rb') as handle:
            header_length = struct.unpack('<Q', handle.read(8))[0]
            if not 2 <= header_length <= 256 * 1024 * 1024:
                raise ValueError(f'invalid header length {header_length}')
            header = json.loads(handle.read(header_length))
            offsets = []
            for tensor_name, tensor in header.items():
                if tensor_name == '__metadata__':
                    continue
                if not isinstance(tensor, dict) or not isinstance(tensor.get('data_offsets'), list):
                    raise ValueError(f'missing data_offsets for {tensor_name}')
                start, end = tensor['data_offsets']
                if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
                    raise ValueError(f'invalid data_offsets for {tensor_name}')
                offsets.append((start, end))
            if not offsets:
                raise ValueError('safetensors file contains no tensor offsets')
            offsets.sort()
            expected_offset = 0
            for start, end in offsets:
                if start != expected_offset:
                    raise ValueError(f'non-contiguous tensor data offset {start}, expected {expected_offset}')
                expected_offset = end
            expected_size = 8 + header_length + expected_offset
            actual_size = shard.stat().st_size
            if actual_size != expected_size:
                raise ValueError(f'wrong file size {actual_size}, expected {expected_size}')
    except (OSError, ValueError, struct.error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f'unreadable safetensors shard {shard}: {exc}') from exc

# A marker is a strict one-line revision lock. It is written by the caller only
# after this verification completes.
if not revision or '\n' in revision:
    raise SystemExit('invalid revision')
PY
}

write_ready_marker() {
  local directory="$1" revision="$2" temporary
  temporary="$(mktemp "$directory/.ready.XXXXXX")"
  printf '%s\n' "$revision" > "$temporary"
  chmod 0644 "$temporary"
  mv -f -- "$temporary" "$directory/.ready"
}

invalidate_ready_marker() {
  local directory="$1" revision="$2" marker="$directory/.ready" current
  [[ -d "$directory" ]] || return 0
  [[ -e "$marker" || -L "$marker" ]] || return 0
  [[ -f "$marker" && ! -L "$marker" ]] || die "refusing non-regular readiness marker: $marker"
  current="$(cat "$marker")"
  [[ "$current" == "$revision" ]] || die "refusing to replace $directory: .ready revision is not $revision"
  # The name is constructed from fixed role paths, checked above, and removed
  # before hf mutates files. An interrupted run cannot leave a stale ready lock.
  rm -f -- "$marker"
}

make_runtime_readable() {
  local directory="$1"
  find "$directory" -type d -exec chmod 0755 {} +
  find "$directory" -type f -exec chmod 0644 {} +
}

download_one() {
  local role="$1" repository="$2" revision="$3" directory="$4" require_weights="$5"
  printf 'Downloading %s at revision %s into %s\n' "$repository" "$revision" "$directory"
  invalidate_ready_marker "$directory" "$revision"
  # No token argument: hf reads HF_TOKEN or an existing secure local login.
  hf download "$repository" --revision "$revision" --local-dir "$directory"
  verify_snapshot "$directory" "$revision" "$require_weights"
  make_runtime_readable "$directory"
  write_ready_marker "$directory" "$revision"
  printf 'READY %s %s\n' "$role" "$revision"
}

if [[ -n "${selected[glm]:-}" ]]; then
  download_one glm "$GLM_REPOSITORY" "$GLM_REVISION" "$MODEL_ROOT/GLM-5.3-Flash-EXL3" 1
fi
if [[ -n "${selected[draft]:-}" ]]; then
  download_one draft "$DRAFT_REPOSITORY" "$DRAFT_REVISION" "$MODEL_ROOT/GLM-5.3-Flash-DFlash2" 1
fi
if [[ -n "${selected[embedding]:-}" ]]; then
  download_one embedding "$EMBEDDING_REPOSITORY" "$EMBEDDING_REVISION" "$MODEL_ROOT/Qwen3-Embedding-0.6B" 1
fi
if [[ -n "${selected[reranker]:-}" ]]; then
  download_one reranker "$RERANKER_REPOSITORY" "$RERANKER_REVISION" "$MODEL_ROOT/Qwen3-Reranker-0.6B" 1
fi
