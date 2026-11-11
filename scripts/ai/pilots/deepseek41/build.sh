#!/usr/bin/env bash
# Run inside the temporary ARM64 helper with a checked-out pinned recipe at /work/recipe.
set -Eeuo pipefail
readonly RECIPE_REV=c7f2b85100f0a7b099c92a4e21825e30d93c9c51
readonly PUBLISH_IMAGE=harbor.rcrumana.xyz/apps-private/tensorfold-deepseek41:mia-c7f2b85
export BUILDX_CONFIG=/work/buildx
[[ "$(uname -m)" == aarch64 ]]
[[ "$(git -C /work/recipe rev-parse HEAD)" == "$RECIPE_REV" ]]
cd /work/recipe
source scripts/config.sh
# Bound compiler parallelism. Runtime source and the entire upstream patch stack stay unchanged.
sed 's/-j"$(nproc)"/-j2/g' zig/Dockerfile > /work/Recipe.Dockerfile
docker buildx inspect deepseek41-build >/dev/null 2>&1 || \
  docker buildx create --name deepseek41-build --driver docker-container \
    --driver-opt memory=4g,cpu-period=100000,cpu-quota=400000 \
    --driver-opt image=harbor.rcrumana.xyz/proxy-dockerhub/moby/buildkit:buildx-stable-1
docker buildx build --builder deepseek41-build --platform linux/arm64 --progress plain \
  -f /work/Recipe.Dockerfile --build-arg "BASE_IMAGE=$BASE_IMAGE" \
  --build-arg "TF_REPO=$TF_REPO" --build-arg "TF_REF=$TF_REF" \
  --build-arg "INPUTS_REF=$INPUTS_REF" --build-arg "ZIG_VERSION=$ZIG_VERSION" \
  --build-arg "ZIG_SHA256=$ZIG_SHA256" --build-arg "ZIG_MIRRORS=$ZIG_MIRRORS" \
  --build-arg "PATCHES_HASH=$(image_hash)" \
  --label "org.opencontainers.image.revision=$RECIPE_REV" -t "$PUBLISH_IMAGE" --push .
docker buildx imagetools inspect "$PUBLISH_IMAGE"
