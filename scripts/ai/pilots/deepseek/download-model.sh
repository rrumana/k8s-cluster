#!/usr/bin/env bash
# Never prints or passes HF_TOKEN as an argument; `hf` reads it from the environment.
set -Eeuo pipefail
umask 022
readonly MODEL_ROOT="${MODEL_ROOT:-/var/lib/ai/models}"
readonly REPOSITORY='deepseek-ai/DeepSeek-V4-Flash-Vision-Exp'
readonly REVISION='86f746b36186f0e567729a5c06a8c918caba82a9'
readonly DESTINATION="$MODEL_ROOT/DeepSeek-V4-Flash-Vision-Exp"
serving_stopped=false
verify_only=false
while (($#)); do
  case "$1" in
    --serving-stopped) serving_stopped=true ;;
    --verify-only) verify_only=true ;;
    *) echo "usage: $0 [--serving-stopped] [--verify-only]" >&2; exit 2 ;;
  esac
  shift
done
[[ -d "$MODEL_ROOT" && -w "$MODEL_ROOT" ]] || { echo "$MODEL_ROOT must already exist and be writable" >&2; exit 1; }
if [[ -e "$DESTINATION/.ready" ]]; then
  "$serving_stopped" || { echo 'existing ready checkpoint requires --serving-stopped' >&2; exit 1; }
  [[ ! -L "$DESTINATION/.ready" && "$(<"$DESTINATION/.ready")" == "$REVISION" ]] || { echo 'refusing unexpected readiness marker' >&2; exit 1; }
  rm -f -- "$DESTINATION/.ready"
fi
if "$verify_only"; then
  [[ -d "$DESTINATION" ]] || { echo "verify-only destination is missing: $DESTINATION" >&2; exit 1; }
else
  command -v hf >/dev/null || { echo 'hf CLI is required' >&2; exit 1; }
  available="$(df -PB1 "$MODEL_ROOT" | awk 'NR==2 {print $4}')"
  (( available >= 190 * 1024 * 1024 * 1024 )) || { echo 'at least 190 GiB free staging space is required' >&2; exit 1; }
  hf download "$REPOSITORY" --revision "$REVISION" --local-dir "$DESTINATION"
fi
env DESTINATION="$DESTINATION" python3 - <<'PY'
import json, os, pathlib, struct
p = pathlib.Path(os.environ["DESTINATION"])
json.loads((p / "config.json").read_text())
indexes = list(p.glob("*.safetensors.index.json"))
if not indexes:
    raise SystemExit("checkpoint safetensors index missing")
weight_files = set()
for index in indexes:
    weight_files.update(json.loads(index.read_text())["weight_map"].values())
if not weight_files:
    raise SystemExit("checkpoint index contains no shards")
for name in sorted(weight_files):
    relative = pathlib.PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts:
        raise SystemExit(f"unsafe shard path: {name}")
    shard = p / name
    try:
        with shard.open('rb') as handle:
            header_length = struct.unpack('<Q', handle.read(8))[0]
            if not 2 <= header_length <= 256 * 1024 * 1024:
                raise ValueError(f"invalid header length {header_length}")
            header = json.loads(handle.read(header_length))
            offsets = []
            for tensor_name, tensor in header.items():
                if tensor_name == '__metadata__':
                    continue
                start, end = tensor['data_offsets']
                if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
                    raise ValueError(f"invalid offsets for {tensor_name}")
                offsets.append((start, end))
            if not offsets:
                raise ValueError("no tensor offsets")
            offsets.sort()
            expected = 0
            for start, end in offsets:
                if start != expected:
                    raise ValueError(f"non-contiguous offset {start}, expected {expected}")
                expected = end
            actual_size = shard.stat().st_size
            expected_size = 8 + header_length + expected
            if actual_size != expected_size:
                raise ValueError(f"wrong size {actual_size}, expected {expected_size}")
    except (OSError, ValueError, KeyError, TypeError, struct.error, json.JSONDecodeError) as exc:
        raise SystemExit(f"invalid safetensors shard {shard}: {exc}") from exc
if not (p / "encoding" / "encoding_dsv4.py").is_file():
    raise SystemExit("model encoding integration is missing")
PY
find "$DESTINATION" -type d -exec chmod 0755 {} +
find "$DESTINATION" -type f -exec chmod 0644 {} +
tmp="$(mktemp "$DESTINATION/.ready.XXXXXX")"; printf '%s\n' "$REVISION" >"$tmp"; mv -f -- "$tmp" "$DESTINATION/.ready"
echo "READY $REVISION"
