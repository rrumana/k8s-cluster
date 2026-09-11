# Spark media workloads

Jellyfin is pinned to `spark-1`; Immich ML to `spark-2`. GLM is unchanged.
Both request one of the three time-sliced GPU claims on their node. These are
shared GPUs, **not memory-isolated GPU partitions**. Container memory limits
do not reserve GPU RAM or guarantee node-level safety on GB10 unified memory.

The production manifests remain in `cluster/apps/media/{jellyfin,immich}`.
Ceph volumes, services, identity integration, and media paths are retained.
Jellyfin's pre-start script preserves `/config/encoding.xml.pre-spark` and
declaratively enables NVENC, disk-backed `/cache/transcodes`, and throttling.
The original encoding settings had hardware acceleration disabled.

## Immich image

The official `v3.1.0-cuda` manifest contains amd64 only. `Dockerfile.immich`
retains the pinned v3.1.0 ARM64 application's code/dependencies, replaces the
CPU ONNX Runtime with the official 1.30.0 ARM64 GPU wheel, and uses CUDA
13.0.2/cuDNN. **Rebuild this image alongside every Immich server upgrade**;
do not independently bump only the server or retag the old ML image.
No model weights, recognition thresholds, or model precision are changed.

The shared Linkerd proxy mirror was amd64-only. Immich ML overrides its proxy
image with the same edge-26.3.3 ARM64 digest via Harbor's GHCR pull-through;
mTLS remains enabled. Update this pin with Linkerd upgrades, or remove the
override once the generic mirror reliably retains multi-architecture indexes.
Jellyfin's SSO init reuses its multi-arch server image and existing plugin.

The operator-only helper manifests in this directory are not reconciled by
Argo CD. `builder-job.yaml` exposes the host Docker socket and must be deleted
after use. Copy the registry config into its writable `/work/registry`, then
use `DOCKER_CONFIG=/work/registry`. The ARM64 BuildKit builder used for this
image was named `spark-media-build` and constrained to 2 CPUs / 2 GiB.
Build with `docker buildx build --platform linux/arm64 -f Dockerfile.immich
-t harbor.rcrumana.xyz/apps-private/immich-machine-learning:<version> --push .`,
then pin the resulting ARM64 manifest digest in the deployment.

## Validation and memory caveat (2026-09-11)

`check-immich-gpu.py` runs six cached real model graphs on synthetic inputs,
asserts finite outputs, and verifies CUDA kernel events in ORT profiles.
All six passed: CLIP text/image (396 kernels each), face detection (141),
face recognition (130), OCR detection (256), OCR recognition (264).
Immich's `/predict` text-search API also returned HTTP 200.

Jellyfin's ARM64 FFmpeg passed H.264 NVENC and NVDEC → CUDA scale → NVENC.
Initially, `cuCtxCreate` failed with `CUDA_ERROR_OUT_OF_MEMORY` even with
roughly 7 GiB MemAvailable. `/proc/buddyinfo` showed no large Normal-zone
free blocks. A one-time `vm.compact_memory=1` on spark-1 resolved it without
restarting GLM or shrinking its KV cache. No persistent sysctl was changed.
If it recurs, inspect fragmentation as well as MemAvailable; a permanently
full unified-memory node is not a reliable operating target. See NVIDIA's
[memory-fragmentation guidance](https://docs.nvidia.com/spark-rapids/user-guide/26.04/faq.html).

Idle Immich models unload after 120 seconds; worker/request concurrency stays
at one to limit memory growth. Both apps have a 4 GiB container memory ceiling.
This migration does not prove safe simultaneous maximum-context GLM inference
and worst-case media processing. Real sustained playback/imports should be
observed before increasing either application's concurrency.

## Production cutover receipts

Deployment revision `504d651` reconciled successfully: both Argo applications
Synced/Healthy, Jellyfin 1/1 on spark-1, Immich ML 2/2 (including Linkerd) on
spark-2, and the Jellyfin identity bootstrap completed. Both public health
endpoints returned HTTP 200. Existing Ceph PVCs were moved, not replaced.

The production Jellyfin container, as its `abc` service user, encoded a
15-second synthetic 1080p30 H.264 clip at 425 fps / 14.1x real time. This is a
codec smoke test, not a promise about subtitle burn-in, HDR or real movies.
Media directories were readable and `/cache/transcodes` writable by `abc`.
An actual request from the meshed Immich server to the ML `/predict` service
returned HTTP 200 in 1046 ms. All six CUDA-profile checks were repeated in the
production ML container with its real `device_id=0` provider options and passed.

Immediately after checks, MemAvailable was about 7.1 GiB / 8.2 GiB on
spark-1 / spark-2 respectively. Existing swap occupancy was 4.0 / 2.6 GiB;
this does not establish active swapping or a worst-case memory guarantee.
The GLM pods remained unchanged with zero restarts and `/health` HTTP 200.
Temporary preflight pods, the privileged Docker-socket build helper, and its
dedicated BuildKit builder/cache were removed; the pinned published image and
production volumes were retained.
