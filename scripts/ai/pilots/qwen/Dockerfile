ARG BASE_IMAGE=vllm/vllm-openai:qwen38-flash-next@sha256:3b0e188ffceb3d07e09c3cb5215433a0020eacf02d7f882ed3a8bfd15454477e
FROM ${BASE_IMAGE}

ARG RECIPE_REVISION=d2ae28a9bedd6f063ee230d616bb320bd54a8f50
COPY files/patch_ple_layer.py files/patch_modelopt_mxfp8.py files/patch_modelopt_fp8_block_moe.py files/patch_qsa_fp8_kv.py files/patch-redact-api-key.py /tmp/qwen-patches/
COPY LICENSE /opt/qwen38-recipe/LICENSE
RUN set -eu; \
    pkg=/usr/local/lib/python3.12/dist-packages/vllm; \
    cp "$pkg/models/qwen3_8_flash_next/nvidia/ple_layer.py" /tmp/qwen-patches/ple_layer_patched.py.orig; \
    cp "$pkg/model_executor/layers/quantization/modelopt.py" /tmp/qwen-patches/modelopt_patched.py.orig; \
    cp "$pkg/models/qwen3_8_flash_next/nvidia/ops/qsa.py" /tmp/qwen-patches/qsa_ops_patched.py.orig; \
    cp "$pkg/models/qwen3_8_flash_next/nvidia/qsa.py" /tmp/qwen-patches/qsa_nvidia_patched.py.orig; \
    python3 /tmp/qwen-patches/patch_ple_layer.py; \
    python3 /tmp/qwen-patches/patch_modelopt_mxfp8.py; \
    python3 /tmp/qwen-patches/patch_modelopt_fp8_block_moe.py; \
    python3 /tmp/qwen-patches/patch_qsa_fp8_kv.py; \
    python3 /tmp/qwen-patches/patch-redact-api-key.py; \
    install -m 0644 /tmp/qwen-patches/ple_layer_patched.py "$pkg/models/qwen3_8_flash_next/nvidia/ple_layer.py"; \
    install -m 0644 /tmp/qwen-patches/modelopt_patched.py "$pkg/model_executor/layers/quantization/modelopt.py"; \
    install -m 0644 /tmp/qwen-patches/qsa_ops_patched.py "$pkg/models/qwen3_8_flash_next/nvidia/ops/qsa.py"; \
    install -m 0644 /tmp/qwen-patches/qsa_nvidia_patched.py "$pkg/models/qwen3_8_flash_next/nvidia/qsa.py"; \
    rm -rf /tmp/qwen-patches
LABEL org.opencontainers.image.source="https://github.com/MiaAI-Lab/Qwen3.8-Flash-Next-Dual-DGX-Sparks" \
      org.opencontainers.image.revision="${RECIPE_REVISION}"
