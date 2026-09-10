#!/usr/bin/env bash
# Run on each Spark only while inference is stopped. Downloads no image.
set -Eeuo pipefail
umask 022
readonly REPOSITORY=nvidia/Qwen3.8-Flash-Next-NVFP4
readonly REVISION=fc694b54fb0174e0913e6adf86691ef85a4ead47
readonly DESTINATION="${MODEL_ROOT:-/var/lib/ai/models}/Qwen3.8-Flash-Next-NVFP4-pilot"
serving_stopped=false
verify_only=false
while (($#)); do
  case "$1" in
    --serving-stopped) serving_stopped=true ;;
    --verify-only) verify_only=true ;;
    *) echo "Usage: $0 --serving-stopped [--verify-only]" >&2; exit 2 ;;
  esac
  shift
done
"$serving_stopped" || { echo "Usage: $0 --serving-stopped [--verify-only]" >&2; exit 2; }
[[ -d "$(dirname "$DESTINATION")" && -w "$(dirname "$DESTINATION")" ]] || { echo 'MODEL_ROOT must already exist and be writable' >&2; exit 1; }
if "$verify_only"; then
  [[ -d "$DESTINATION" ]] || { echo "Verification target does not exist: $DESTINATION" >&2; exit 1; }
else
  command -v hf >/dev/null || { echo 'Hugging Face CLI (hf) is required' >&2; exit 1; }
  free="$(df -PB1 "$(dirname "$DESTINATION")" | awk 'NR==2 {print $4}')"
  (( free >= 150 * 1024 * 1024 * 1024 )) || { echo '150 GiB free staging room is required' >&2; exit 1; }
fi
marker="$DESTINATION/.ready"
if [[ -e "$marker" || -L "$marker" ]]; then
  [[ -f "$marker" && ! -L "$marker" ]] || { echo "Refusing non-regular readiness marker: $marker" >&2; exit 1; }
  [[ "$(cat "$marker")" == "$REVISION" ]] || { echo "Refusing unexpected readiness revision in $marker" >&2; exit 1; }
  rm -f -- "$marker"
fi
if ! "$verify_only"; then
  hf download "$REPOSITORY" --revision "$REVISION" --local-dir "$DESTINATION"
fi
env DESTINATION="$DESTINATION" REVISION="$REVISION" python3 - <<'PY'
import json, os, pathlib, struct
root = pathlib.Path(os.environ["DESTINATION"])
config = json.loads((root / "config.json").read_text())
n = config["text_config"]["num_hidden_layers"]
for filename in ("config.json", "hf_quant_config.json"):
    path = root / filename
    if not path.exists():
        continue
    doc = json.loads(path.read_text())
    quant = doc.get("quantization_config") or doc.get("quantization") or doc
    layers = quant.get("quantized_layers", {})
    for key, value in list(layers.items()):
        if isinstance(key, str) and isinstance(value, dict) and key.startswith("mtp.layers.") and value.get("quant_algo") == "FP8_PB_WO" and value.get("group_size") == 128:
            value["quant_algo"] = "FP8_BLOCK_SCALES"
    for key, value in list(layers.items()):
        if key.startswith("mtp.layers.0."):
            alias = key.replace("mtp.layers.0.", f"mtp.layers.{n}.", 1)
            copied = dict(value) if isinstance(value, dict) else value
            if isinstance(copied, dict) and copied.get("quant_algo") == "FP8_PB_WO" and copied.get("group_size") == 128:
                copied["quant_algo"] = "FP8_BLOCK_SCALES"
            layers.setdefault(alias, copied)
    path.write_text(json.dumps(doc, indent=2) + "\n")
index = json.loads((root / "model.safetensors.index.json").read_text())
names = sorted(set(index["weight_map"].values()))
if not names:
    raise SystemExit("safetensors index names no weight shards")
for name in names:
    relative = pathlib.PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise SystemExit(f"unsafe shard path in index: {name}")
    shard = root / relative
    try:
        with shard.open("rb") as handle:
            header_len = struct.unpack("<Q", handle.read(8))[0]
            if not 2 <= header_len <= 256 * 1024 * 1024:
                raise ValueError(f"invalid header length {header_len}")
            header = json.loads(handle.read(header_len))
        offsets = []
        for tensor, metadata in header.items():
            if tensor == "__metadata__":
                continue
            if not isinstance(metadata, dict) or not isinstance(metadata.get("data_offsets"), list) or len(metadata["data_offsets"]) != 2:
                raise ValueError(f"invalid data_offsets for {tensor}")
            start, end = metadata["data_offsets"]
            if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
                raise ValueError(f"invalid data_offsets for {tensor}")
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
        expected_size = 8 + header_len + expected
        if actual_size != expected_size:
            raise ValueError(f"wrong size {actual_size}, expected {expected_size}")
    except (OSError, ValueError, struct.error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f"invalid safetensors shard {shard}: {exc}") from exc
PY
find "$DESTINATION" -type d -exec chmod 0755 {} +
find "$DESTINATION" -type f -exec chmod 0644 {} +
temporary="$(mktemp "$DESTINATION/.ready.XXXXXX")"
printf '%s\n' "$REVISION" > "$temporary"
chmod 0644 "$temporary"
mv -f -- "$temporary" "$marker"
printf 'READY %s at %s\n' "$REVISION" "$DESTINATION"
