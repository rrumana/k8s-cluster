#!/usr/bin/env bash
# Build only; --push is an explicit separate action. Run on ARM64.
set -Eeuo pipefail

readonly RECIPE_URL='https://github.com/MiaAI-Lab/DeepSeek-v4-Flash-DSpark-2x-DGX-Spark.git'
readonly RECIPE_REVISION='f3d76450e075d5f89698aed2e865655f0b7eeb1c'
readonly IMAGE='harbor.rcrumana.xyz/apps-private/vllm-deepseek-v4-vision:recipe-f3d7645'
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
publish=false
case "${1:-}" in --push) publish=true ;; '') ;; *) echo "usage: $0 [--push]" >&2; exit 2 ;; esac
[[ "$(uname -m)" == aarch64 ]] || { echo 'build requires an ARM64 host' >&2; exit 1; }

build_dir="$(mktemp -d /var/tmp/deepseek-pilot-build.XXXXXX)"
echo "build evidence retained at $build_dir"
git clone --quiet --no-checkout "$RECIPE_URL" "$build_dir/source"
git -C "$build_dir/source" checkout --quiet --detach "$RECIPE_REVISION"
[[ "$(git -C "$build_dir/source" rev-parse HEAD)" == "$RECIPE_REVISION" ]]
cp "$script_dir/Dockerfile" "$script_dir/pilot-entrypoint.sh" "$script_dir/resolve-gid.py" "$build_dir/source/"
docker build --platform linux/arm64 --progress plain \
  --build-arg RECIPE_REVISION="$RECIPE_REVISION" -f "$build_dir/source/Dockerfile" \
  -t "$IMAGE" "$build_dir/source"
docker image inspect "$IMAGE" --format 'image={{.Id}} revision={{index .Config.Labels "org.opencontainers.image.revision"}}'
if "$publish"; then
  docker push "$IMAGE"
fi
