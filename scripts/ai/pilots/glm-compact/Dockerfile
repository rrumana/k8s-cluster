# Context is the pinned coolbho3k recipe checkout, not this repository.
ARG BASE=glm53-compact-base:ab1102a
FROM ${BASE}
COPY docker/glm_decode_first_scheduler.py /usr/local/lib/python3.12/dist-packages/glm_decode_first_scheduler.py
COPY scheduler_profiles/adaptive.json /opt/glm53/adaptive-scheduler.json
COPY chat_template_mm.jinja /opt/glm53/chat_template.jinja
# Kubernetes bypasses the upstream entrypoint. Bake source patches; their
# runtime behavior remains selected by the declarative environment.
RUN GLM53_SPINWAIT_MS=16 python3 /opt/glm53/patch_spinwait.py \
    && python3 /opt/glm53/patch_adaptive_k.py \
    && GLM53_DENSE_FP8=dense,kda python3 /opt/glm53/patch_dense_fp8.py \
    && python3 -m py_compile /usr/local/lib/python3.12/dist-packages/glm_decode_first_scheduler.py
LABEL org.opencontainers.image.source="https://github.com/coolbho3k/GLM-5.3-Flash-NVFP4-DFlash2-2x-DGX-Spark" \
      org.opencontainers.image.revision="ab1102a8fd2c8a7102bdbfcda0f1402e37504073"
