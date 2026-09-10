#!/usr/bin/env bash
# Full pinned EXL3 build. Do not run upstream host/network/lifecycle scripts.
set -Eeuo pipefail
readonly REVISION=1caea9a10b26ae93b88d08e82d1e7abb0dc45a42
readonly SOURCE=https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks.git
readonly BASE_TAG=mia-glm53-base:1caea9a
readonly IMAGE=harbor.rcrumana.xyz/apps-private/vllm-glm53:exl3-1caea9a-adaptive1
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd -- "$script_dir/../.." && pwd)"
publish=false
case "${1:-}" in
  --push) publish=true ;;
  '') ;;
  *) printf 'Usage: %s [--push]\n' "$0" >&2; exit 2 ;;
esac
[[ "$(uname -m)" == aarch64 ]] || { echo 'Build requires an ARM64 host' >&2; exit 1; }
build_dir="$(mktemp -d /var/tmp/mia-glm53-build.XXXXXX)"
# Preserve checkout/build evidence for failed or interrupted builds.
printf 'Build source: %s\n' "$build_dir"
git clone --quiet --no-checkout "$SOURCE" "$build_dir/source"
git -C "$build_dir/source" checkout --quiet --detach "$REVISION"
[[ "$(git -C "$build_dir/source" rev-parse HEAD)" == "$REVISION" ]]
docker build --platform linux/arm64 --progress plain \
  --build-arg GLM53_RECIPE_STAMP="$REVISION" \
  -f "$build_dir/source/Dockerfile" -t "$BASE_TAG" "$build_dir/source"
docker build --platform linux/arm64 --progress plain \
  --build-arg BASE="$BASE_TAG" \
  -f "$repository_root/cluster/apps/ai/vllm/image/Dockerfile" \
  -t "$IMAGE" "$build_dir/source"
docker image inspect "$IMAGE" --format 'image={{.Id}} revision={{index .Config.Labels "org.opencontainers.image.revision"}}'
if "$publish"; then
  docker push "$IMAGE"
fi
