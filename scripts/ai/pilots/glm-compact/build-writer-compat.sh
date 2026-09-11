#!/usr/bin/env bash
# Inside the existing temporary build helper; no base rebuild or model downloads.
set -Eeuo pipefail
export BUILDX_CONFIG=/work/buildx
[[ "$(uname -m)" == aarch64 ]]
[[ -f /work/operator/Dockerfile.writer-compat ]]
[[ -f /work/operator/glm_fp8_writer_compat.py ]]
docker buildx inspect glm-compact-build >/dev/null
docker buildx build --builder glm-compact-build --platform linux/arm64 \
  --progress plain -f /work/operator/Dockerfile.writer-compat \
  -t harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-3 \
  --push /work/operator
docker buildx imagetools inspect harbor.rcrumana.xyz/apps-private/vllm-glm53:compact-ab1102a-3
