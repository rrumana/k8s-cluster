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
The image build does not modify model weights, recognition thresholds, or
model precision. Model selection is managed separately by the Immich
system-config ExternalSecret.

The shared Linkerd proxy mirror was amd64-only. Immich ML overrides its proxy
image with the same edge-26.3.3 ARM64 digest via Harbor's GHCR pull-through;
mTLS remains enabled. Update this pin with Linkerd upgrades, or remove the
override once the generic mirror reliably retains multi-architecture indexes.
Jellyfin's SSO init reuses its multi-arch server image and existing plugin.

Keep `Dockerfile.immich` as the reproducible source for the deployed image.
From this directory, use an authenticated ARM64-capable Buildx builder:

```sh
docker buildx build --platform linux/arm64 -f Dockerfile.immich \
  -t harbor.rcrumana.xyz/apps-private/immich-machine-learning:<version> --push .
```

Replace `<version>` with the new version tag, then pin the resulting ARM64
manifest digest in the deployment. Schedule builds outside inference/media
load tests; the migration's dedicated builder was limited to 2 CPUs / 2 GiB.
The temporary Docker-socket Job and both preflight Pod manifests were retired
after cutover and are available in Git history, not active GitOps resources.

## Validation and memory caveat (2026-09-11)

The migration's now-retired GPU-check script ran six cached real model graphs
on synthetic inputs, asserted finite outputs, and verified CUDA kernel events
in ORT profiles. It used the previous CLIP/face/mobile OCR models, not the
larger models selected for the subsequent burn-in.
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

Immich model idle expiry is configured at 120 seconds; ML worker/request
concurrency stays at one to limit memory growth. This is separate from Immich
server job-queue concurrency. Jellyfin has a 4 GiB container memory ceiling;
Immich ML has an 8 GiB ceiling (commit `8a249ae`). Current selections are
`ViT-L-14-336__openai`, `antelopev2`, and `PP-OCRv5_server`.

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

## Mixed-workload burn-in and overload boundary (2026-09-11 PDT)

The operator accepted the Spark media migration after exercising multi-agent
GLM, forced high-quality Blu-ray transcoding (up to 4x playback), and Immich
ML jobs together. The reviewed 09:20–09:54 window showed:

- No GLM application errors or restarts; single-request decode-only reporting
  intervals reached 14.4–18.2 tokens/s. Tool-loop/prefill intervals are not
  directly comparable with uninterrupted decode.
- 1,589 successful face-detection results, no Immich server warnings/errors,
  and no ML container OOM events or restarts.
- No detected encoder failures in 13 recently modified FFmpeg logs. Two HLS
  warnings and one missing-segment error coincided with successful transcode
  stops/seeks/quality changes. Longer transcodes reported 6.07x and 8.04x.
- Unchanged GPU thermal/power-throttling counters compared with the earlier
  check. Earlier NVIDIA allocation errors on spark-2 at 09:17 did not recur
  in this window. Available host memory was approximately 7 / 2.7 GiB on
  spark-1 / spark-2 at the later snapshot.

After further operator overrides increased job parallelism and enabled OCR,
the operator observed available memory reaching zero on spark-2. Its last
Kubernetes lease renewal was 10:09:52 PDT; SSH banner exchange, container exec,
and metrics requests subsequently timed out while ping continued to work.
The operator also reported continued job progress after resuming work.
After the restart, previous-boot kernel logs confirmed repeated NVIDIA
`NV_ERR_NO_MEMORY` allocation failures at 10:09:18–10:09:49 and again at
10:15:58. `NvmlTaskRunner` and `gpu-feature-dis` were reported blocked for
122 seconds, subsequently increasing past 600 seconds. This establishes GPU
allocation failures and stuck management tasks during the incident, not the
identity of the allocating application or a proven driver deadlock mechanism.
Spark-2 was temporarily cordoned for recovery. The operator restarted it;
subsequent checks found SSH working and the node Ready and uncordoned.

The accepted baseline is the existing GitOps configuration, not the temporary
triple-digit job-concurrency overrides. This burn-in does **not** establish
safe simultaneous full 2M-context occupancy and worst-case media/ML load, or
that zero host memory headroom is safe. No production limits, model settings,
or GLM cache geometry were changed as part of repository cleanup.
