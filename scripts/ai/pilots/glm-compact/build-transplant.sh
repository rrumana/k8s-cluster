#!/usr/bin/env bash
# Run only in the existing operator build helper. No model downloads.
set -Eeuo pipefail
export BUILDX_CONFIG=/work/buildx
readonly MIA_REV=1caea9a10b26ae93b88d08e82d1e7abb0dc45a42
[[ "$(uname -m)" == aarch64 ]]
[[ -f /work/operator/Dockerfile.transplant ]]
if [[ ! -d /work/mia/.git ]]; then
  git clone --filter=blob:none https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks.git /work/mia
fi
git -C /work/mia checkout --detach "$MIA_REV"
[[ "$(git -C /work/mia rev-parse HEAD)" == "$MIA_REV" ]]
docker buildx inspect glm-compact-build >/dev/null
docker buildx build --builder glm-compact-build --platform linux/arm64 \
  --progress plain --build-context mia=/work/mia \
  -f /work/operator/Dockerfile.transplant \
  -t harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-4 \
  --push /work/operator
docker buildx imagetools inspect harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-4
