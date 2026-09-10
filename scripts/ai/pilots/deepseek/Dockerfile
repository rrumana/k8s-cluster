ARG BASE=ghcr.io/anemll/dspark-vllm-gx10:0.1.1@sha256:a83948492cf13df455170fb42885f5ef4db54fefe0feff0f841ecbff464ac9d8
FROM ${BASE}

ARG RECIPE_REVISION
LABEL org.opencontainers.image.source="https://github.com/MiaAI-Lab/DeepSeek-v4-Flash-DSpark-2x-DGX-Spark" \
      org.opencontainers.image.revision="${RECIPE_REVISION}"

COPY patches/ /opt/dspark-patches/
COPY LICENSE /opt/dspark-pilot/source-notices/LICENSE
COPY pilot-entrypoint.sh resolve-gid.py /opt/dspark-pilot/
RUN chmod 0555 /opt/dspark-pilot/pilot-entrypoint.sh /opt/dspark-pilot/resolve-gid.py \
 && find /opt/dspark-patches -type f -exec chmod 0444 {} +

ENTRYPOINT ["/opt/dspark-pilot/pilot-entrypoint.sh"]
