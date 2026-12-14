# syntax=docker/dockerfile:1
ARG BASE_IMAGE
FROM ${BASE_IMAGE} AS build
ARG RECIPE_REV
ARG ENGINE_REV
ARG INPUTS_REV
WORKDIR /build
RUN git init -q recipe && git -C recipe fetch -q --depth=1 https://github.com/MiaAI-Lab/DeepSeek-v4.1-Flash-1017-2x-DGX-Sparks.git "$RECIPE_REV" && \
    git -C recipe checkout -q --detach FETCH_HEAD && test "$(git -C recipe rev-parse HEAD)" = "$RECIPE_REV"
COPY patches/ /build/patches/
RUN for source in engine inputs; do \
      if [ "$source" = engine ]; then revision="$ENGINE_REV"; patches=patches; else revision="$INPUTS_REV"; patches=patches-inputs; fi && \
      git init -q "$source" && git -C "$source" fetch -q --depth=1 https://github.com/bertholomus/TensorFold.git "$revision" && \
      git -C "$source" checkout -q --detach FETCH_HEAD && test "$(git -C "$source" rev-parse HEAD)" = "$revision" && \
      for patch in /build/recipe/zig/"$patches"/*.patch /build/patches/1214-"$source".patch; do \
        git -C "$source" apply "$patch" || exit 1; \
      done || exit 1; \
    done
WORKDIR /build/engine
RUN /opt/zig/zig build -j1 -Dnvcc=/usr/local/cuda/bin/nvcc -Dsm=121 -Doptimize=ReleaseFast --prefix /build/kernels fatbins && \
    /opt/zig/zig build -j1 -Dtarget=aarch64-linux-gnu.2.39 -Dfatbins=/build/kernels/fatbin -Doptimize=ReleaseFast --prefix /build/out native tf-dsv41-lanes
WORKDIR /build/inputs
RUN /opt/zig/zig build -j1 -Dtarget=aarch64-linux-gnu.2.39 -Doptimize=ReleaseFast --prefix /build/out tf-dsv41-rank-cache
FROM ${BASE_IMAGE}
COPY --from=build /build/out/ /opt/tensorfold/
