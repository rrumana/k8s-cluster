#!/usr/bin/env bash
# Build only. --push is the sole operation that changes a registry.
set -Eeuo pipefail
readonly RECIPE_URL=https://github.com/MiaAI-Lab/Qwen3.8-Flash-Next-Dual-DGX-Sparks.git
readonly RECIPE_REVISION=d2ae28a9bedd6f063ee230d616bb320bd54a8f50
readonly IMAGE=harbor.rcrumana.xyz/apps-private/vllm-qwen38-next:pilot-d2ae28a
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
publish=false
case "${1:-}" in --push) publish=true ;; '') ;; *) echo "Usage: $0 [--push]" >&2; exit 2 ;; esac
[[ "$(uname -m)" == aarch64 ]] || { echo 'Build on an ARM64 Spark node' >&2; exit 1; }
build_dir="$(mktemp -d /var/tmp/qwen38-pilot.XXXXXX)"
printf 'Preserving build evidence at %s\n' "$build_dir"
git clone --quiet --no-checkout "$RECIPE_URL" "$build_dir/source"
git -C "$build_dir/source" checkout --quiet --detach "$RECIPE_REVISION"
[[ "$(git -C "$build_dir/source" rev-parse HEAD)" == "$RECIPE_REVISION" ]]
cp "$script_dir/patch-redact-api-key.py" "$build_dir/source/files/patch-redact-api-key.py"
docker build --platform linux/arm64 --pull=false \
  --build-arg RECIPE_REVISION="$RECIPE_REVISION" \
  -f "$script_dir/Dockerfile" -t "$IMAGE" "$build_dir/source"
docker image inspect "$IMAGE" --format 'image={{.Id}} recipe={{index .Config.Labels "org.opencontainers.image.revision"}}'
if "$publish"; then docker push "$IMAGE"; fi
printf 'Before rollout, replace PILOT_IMAGE_DIGEST in manifests.yaml with the pushed arm64 digest.\n'
