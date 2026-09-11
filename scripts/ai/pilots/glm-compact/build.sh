#!/usr/bin/env bash
# Run inside the temporary ARM64 Docker-socket build helper, after copying
# this directory to /work/operator. Does not run upstream host launch scripts.
set -Eeuo pipefail
readonly RECIPE_REV=ab1102a8fd2c8a7102bdbfcda0f1402e37504073
readonly SPARKINFER_REV=3a437ab5168060e4d625f05e1625c04089f1ba37
readonly IMAGE=harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-1
export BUILDX_CONFIG=/work/buildx
[[ "$(uname -m)" == aarch64 ]]
[[ -f /work/operator/Dockerfile ]]
if [[ ! -d /work/recipe/.git ]]; then
  git clone --filter=blob:none https://github.com/coolbho3k/GLM-5.3-Flash-NVFP4-DFlash2-2x-DGX-Spark.git /work/recipe
fi
git -C /work/recipe checkout --detach "$RECIPE_REV"
[[ "$(git -C /work/recipe rev-parse HEAD)" == "$RECIPE_REV" ]]
if [[ ! -d /work/sparkinfer/.git ]]; then
  git clone --filter=blob:none https://github.com/local-inference-lab/sparkinfer.git /work/sparkinfer
  git -C /work/sparkinfer checkout --detach "$SPARKINFER_REV"
  git -C /work/sparkinfer apply --check /work/recipe/vendor/sparkinfer-glm53-fp8-zero-rope.patch
  git -C /work/sparkinfer apply /work/recipe/vendor/sparkinfer-glm53-fp8-zero-rope.patch
fi
# Mechanical build-only adjustment: two compiler workers, unchanged runtime.
sed 's/^ENV MAX_JOBS=8$/ENV MAX_JOBS=2/' /work/recipe/overlay-exl3-fp8/Dockerfile > /work/operator/Upstream.Dockerfile
docker buildx inspect glm-compact-build >/dev/null 2>&1 || \
  docker buildx create --name glm-compact-build --driver docker-container \
    --driver-opt memory=6g,cpu-period=100000,cpu-quota=400000 \
    --driver-opt image=harbor.rcrumana.xyz/proxy-dockerhub/moby/buildkit:buildx-stable-1
docker buildx build --builder glm-compact-build --platform linux/arm64 \
  --progress plain --build-context sparkinfer=/work/sparkinfer \
  -f /work/operator/Upstream.Dockerfile \
  -t harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-base-ab1102a \
  --push /work/recipe
base_digest="$(docker buildx imagetools inspect harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-base-ab1102a --format '{{.Manifest.Digest}}')"
[[ "$base_digest" =~ ^sha256:[a-f0-9]{64}$ ]]
docker buildx build --builder glm-compact-build --platform linux/arm64 \
  --progress plain \
  --build-arg "BASE=harbor.rcrumana.xyz/apps-private/vllm-glm53@$base_digest" \
  -f /work/operator/Dockerfile -t "$IMAGE" --push /work/recipe
docker buildx imagetools inspect "$IMAGE"
