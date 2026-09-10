# Build context is the audited MiaAI source checkout, not this repository.
ARG BASE=mia-glm53-base:1caea9a
FROM ${BASE}
COPY overlay/patch_glm_video_placeholders.py /opt/glm53/patch_glm_video_placeholders.py
COPY overlay/patch_spinwait.py /opt/glm53/patch_spinwait.py
COPY overlay/patch_adaptive_k.py /opt/glm53/patch_adaptive_k.py
# Upstream start.sh normally applies these inside each container at launch.
# Bake their default behavior so serving never fetches or modifies runtime code.
RUN python3 /opt/glm53/patch_glm_video_placeholders.py \
    && python3 /opt/glm53/patch_spinwait.py \
    && python3 /opt/glm53/patch_adaptive_k.py
LABEL org.opencontainers.image.source="https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks" \
      org.opencontainers.image.revision="1caea9a10b26ae93b88d08e82d1e7abb0dc45a42"
COPY LICENSE LICENSE.MIT /opt/glm53/source-notices/
