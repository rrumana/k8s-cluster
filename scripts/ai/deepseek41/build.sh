#!/usr/bin/env bash
# Build on ARM64 from a separately checked-out pinned recipe.
set -Eeuo pipefail
readonly RECIPE_REV=c7f2b85100f0a7b099c92a4e21825e30d93c9c51
readonly PUBLISH_IMAGE=harbor.rcrumana.xyz/apps-private/tensorfold-deepseek41:mia-c7f2b85
export BUILDX_CONFIG="${BUILDX_CONFIG:-${XDG_CACHE_HOME:-$HOME/.cache}/deepseek41-buildx}"
[[ "$(uname -m)" == aarch64 ]]
recipe_dir=${1:?Supply the pinned recipe checkout directory}
[[ "$(git -C "$recipe_dir" rev-parse HEAD)" == "$RECIPE_REV" ]]
if [[ -n "$(git -C "$recipe_dir" status --porcelain --untracked-files=all)" ]]; then
  echo 'The recipe checkout must have no staged, unstaged or untracked changes.' >&2
  exit 1
fi
cd "$recipe_dir"
# shellcheck source=/dev/null
source scripts/config.sh
# Bound compiler parallelism. Runtime source and the entire upstream patch stack stay unchanged.
build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
# Match the upstream Dockerfile's literal command substitution.
# shellcheck disable=SC2016
sed 's/-j"$(nproc)"/-j2/g' zig/Dockerfile > "$build_dir/Recipe.Dockerfile"
docker buildx inspect deepseek41-build >/dev/null 2>&1 || \
  docker buildx create --name deepseek41-build --driver docker-container \
    --driver-opt memory=4g,cpu-period=100000,cpu-quota=400000 \
    --driver-opt image=harbor.rcrumana.xyz/proxy-dockerhub/moby/buildkit:buildx-stable-1
docker buildx build --builder deepseek41-build --platform linux/arm64 --progress plain \
  -f "$build_dir/Recipe.Dockerfile" --build-arg "BASE_IMAGE=$BASE_IMAGE" \
  --build-arg "TF_REPO=$TF_REPO" --build-arg "TF_REF=$TF_REF" \
  --build-arg "INPUTS_REF=$INPUTS_REF" --build-arg "ZIG_VERSION=$ZIG_VERSION" \
  --build-arg "ZIG_SHA256=$ZIG_SHA256" --build-arg "ZIG_MIRRORS=$ZIG_MIRRORS" \
  --build-arg "PATCHES_HASH=$(image_hash)" \
  --label "org.opencontainers.image.revision=$RECIPE_REV" -t "$PUBLISH_IMAGE" --push .
docker buildx imagetools inspect "$PUBLISH_IMAGE"
