# GLM tuning and Spark coexistence (2026-09-10)

Historical Mia-runtime results. The live manifests now use the separately
pinned [compact-cache pilot](ai-glm-compact.md); the limits, image and transplant
settings below are retained as the prior control, not current deployment state.

The user selected GLM after the matched recipe comparison. This is a tuning
pilot, not a claim that maximum context or concurrent media/ML is qualified.
Qwen was parked through GitOps before restoring the GLM pair; all three model
downloads and previous image pins remain available for rollback.

## Candidate and controls

- Mia recipe: `1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`.
- Derived adaptive image:
  `sha256:1e9621dbb02f946eff88d9ef5247dc0cdd5fe653f280b4a8e3833d92e8a5328c`.
- Adaptive verification: EMA selecting 2/4/7 verified drafts, DFlash still
  proposes seven. Expanded CUDA graph shapes cover all three lengths at C1–C4.
  The patch is baked into the image, not fetched/applied at container startup.
  A read-only, absent override path prevents a stale cache JSON changing policy.
- Candidate: 500,000 maximum total tokens, four active sequences, 7,168 batched
  tokens, fixed **11.5 GiB per rank** KV budget. This is not four full 500K
  contexts. Hybrid block geometry makes tokens/GiB depend on the context cap;
  read the actual engine pool and concurrency estimate at each boot.
- Target FP8 KV and stock BF16 dense projections; dense-FP8 remains disabled.
- Abliteration must use explicit `transplant`, never upstream `auto`/`proj`.
  It is tested separately from adaptive verification because it changes target
  weights and may change draft acceptance and quality. No model files are edited.

The previous matched GLM run had a 131,072 context cap, 12.52 GiB automatically
sized KV, 189,678 logical cache tokens, and minimum host MemAvailable of
7.15/9.86 GiB. These are **previous measured** figures, not the candidate's.

### Adaptive-only measured pass

The candidate boot reported **523,041 logical KV tokens**, or 1.05x 500,000,
with 11.5 GiB KV per rank and 82.05 GiB reported model allocation per rank.
It captured uniform decode lengths `[3, 5, 8]`; live scheduler histograms
confirmed that verification actually selected 2/4/7 rather than only accepting
an unused environment variable.

One matched low-effort pass (same eight prompts, C1 then two C4 batches,
4096 output cap, temperature zero) completed 2026-09-10 23:27 UTC:

| Configuration | C1 output tokens / total latency | C4 two-batch elapsed | Exact JSON | Truncated |
| --- | --- | --- | --- | --- |
| Previous GLM 131K baseline | 2,190 / 92.21 s | 49.16 s | 8/8 | 0/16 |
| Adaptive + fixed 500K geometry | 2,226 / 88.13 s | 43.32 s | 8/8 | 0/16 |
| Adaptive + transplant, same 500K geometry | 2,077 / 79.51 s | 47.05 s | 8/8 | 0/16 |

This is an overall configuration comparison, not an isolated adaptive-k A/B:
cache geometry and allocated bytes changed too, and only one repetition was
run. C4 prose improved while C4 JSON slowed. Prose is not an accuracy pass:
the incident answer still overclaims recovery of attempted uploads, and several
answers exceed requested word counts. The small corpus cannot establish general
intelligence or absence of quality regressions.

During the 23:25:00–23:27:08 sampling interval, minimum/median MemAvailable was
10.10/10.14 GiB on spark-1 and 11.91/11.96 GiB on spark-2. Swap-out was zero
on both; swap-in was 16.19/0.70 MiB. These are GLM-only short-request samples,
not a coexistence or long-context stress result.

The transplant pass (23:35:55–23:37:50 UTC sampled interval) had
9.52/9.59 GiB minimum/median available on spark-1 and 11.37/11.73 GiB on
spark-2. Swap-out was 0/0.14 MiB; swap-in 14.62/0.45 MiB. C1 generated
249 reasoning / 1,812 final-answer retokenized tokens, versus 232/1,978 for
adaptive-only and 226/1,948 for the original baseline. Native total counts
include delimiters and therefore do not exactly equal the channel sums.
The transplant's shorter C1 answers helped end-to-end latency; its C4 result
was slower than adaptive-only. The incident answer no longer incorrectly
claimed that every attempted upload recovered, but the small sample does not
prove the edit improves quality, and prose length/factual issues remain.

### Near-window capacity and post-load smoke

The fresh-prefix capacity run accepted **489,987 actual prompt tokens**, with a
2,048 output cap and low reasoning enabled. Its exact JSON check passed without
truncation: cold-prefix TTFT **346.875 s**, end-to-end **349.171 s**. An identical
warm-prefix request passed with **3.429 s** TTFT and **6.149 s** end-to-end.
"Cold" refers to an uncached prefix in an already running/warmed engine, not a
cold boot. This padded archive/event-reduction test proves capacity and a simple
answer, not broad long-context reasoning quality. Cached latency must not be
presented as fresh-prefill performance.

Across the 23:45:11–23:51:14 UTC sampling interval, minimum MemAvailable was
**6.43 GiB on spark-1 / 8.56 GiB on spark-2**, versus 9.52/11.37 GiB in the
short transplant pass. Swap-out was 6.05/0.09 MiB; sampled memory PSI averages
were zero. Cache occupancy reached about 99.6%. The counter was still zero
during cold prefill, but a final Prometheus audit found **four KV preemptions**
by 23:51:15 UTC, around the end of the warm retry. Both answers passed, with
no OOMs or pod restarts; this is not a zero-preemption capacity result. The
explicit pool remains 11.5 GiB per rank
(23 GiB physical across the pair), **523,041 logical tokens total**. Long prefill
needs memory beyond the preallocated cache; do not increase its byte budget
without measuring companion loads. Neither Jellyfin nor Immich-ML was moved.
A post-load two-image red/blue vision check passed in 9.04 s; that isolated
vision smoke used thinking off, not the reasoning-enabled comparison profile.

The gateway smoke initially exposed LiteLLM rejecting top-level
`reasoning_effort` for its unknown custom OpenAI model name. The per-model
`allowed_openai_params: [reasoning_effort]` fix rolled out through GitOps in
`35f7303`. A subsequent low-effort tool-call request (also setting native chat
template effort) returned the expected `get_weather` call for Portland, Oregon,
in 4.151 s, 177 prompt / 14 completion tokens. Both gateway replicas and both
GLM ranks were healthy; GLM ranks retained zero restarts. This does not exercise
human browser sessions or prove general tool-use accuracy.

Receipts are in [the tuning benchmark directory](benchmarks/2026-09-10/glm-tuning/).

## Companion budget and acceptance gates

Each Spark exposes about 121.69 GiB RAM to Linux. On 2026-09-10, Prometheus
`max by (container) (max_over_time(container_memory_working_set_bytes{namespace="media",container=~"jellyfin|immich-machine-learning"}[7d]))`
reported 1,857,478,656 bytes (1.73 GiB) for Jellyfin and 5,146,619,904 bytes
(4.79 GiB) for Immich-ML. Their current idle usage was about 572/235 MiB.
These are existing non-Spark deployments: they do not include a measured GB10
CUDA backend, 4K HDR transcode load or ML model-loading peak.

Prefer Jellyfin on spark-1 and Immich-ML on spark-2, since the head rank has
less spare memory. Initial planning reserves are 4 GiB for Jellyfin, 6–8 GiB
for Immich-ML, plus at least 2–3 GiB of host/CUDA transient margin **after**
those processes are active. Revise using real concurrent pilot measurements.
The current 12/48 GiB media limits are not safe additive Spark reservations.
GPU time-sharing allocatable claims do not provide memory or fault isolation.

Companion portability check: the published Immich
`ghcr.io/immich-app/immich-machine-learning:v3.1.0-cuda` manifest has an AMD64
image, not an ARM64 CUDA image. A GPU ML pilot therefore needs a separately
validated ARM64 CUDA/ONNX Runtime GPU build. The plain `v3.1.0` image **does**
publish native ARM64 (child manifest
`sha256:3c9f3128955d4069f53de10a498aed06e86140a3b2acac65a580808a8dd605eb`),
so CPU-only ML on Spark is a simpler first option without a custom build.
The [pinned workflow](https://github.com/immich-app/immich/blob/v3.1.0/.github/workflows/docker.yml#L111-L136)
explicitly restricts the CUDA flavor to AMD64. The exact Jellyfin LinuxServer tag does have
ARM64 packaging and NVENC/NVDEC-enabled FFmpeg. Its actual encode, decode and
CUDA-filter paths still need a GB10 test. Neither media deployment was moved.
See the [Immich ARM64 CUDA discussion](https://github.com/immich-app/immich/discussions/10647)
and [Jellyfin NVIDIA documentation](https://jellyfin.org/docs/general/post-install/transcoding/hardware-acceleration/nvidia/).

Do not target literal zero MemAvailable. Reclaimable filesystem cache may use
otherwise idle RAM, but non-reclaimable CUDA allocations cannot safely consume
every last page: requests, graph capture, image decode and model loading have
transient needs. Stop increasing the KV budget if headroom falls below the
companion reserve, swap I/O becomes sustained, memory PSI rises persistently,
allocation retries appear, or workloads are evicted/restarted. Do not deliberately
drive the hosts to OOM to discover a limit. Preserve the successful lower rung.

## OS compression

Both hosts run `6.17.0-1032-nvidia`, with a 16 GiB `/swap.img`, swappiness 60,
and zswap available but disabled. Its current parameters select LZO/zsmalloc
and a 20% maximum pool. No kernel, boot, swap or sysctl changes were made.

DGX OS is Ubuntu-based, not locked against normal administration. A small,
bounded zswap trial could reduce disk I/O for cold CPU anonymous pages, but its
compressed pool itself occupies shared RAM. It does not transparently compress
the active CUDA model/KV buffers. Do not count free swap as extra fast GPU
capacity, layer zram and zswap without a reason, disable swap under pressure,
or run periodic `drop_caches` as a serving optimization.

Sources: [Linux zswap](https://docs.kernel.org/admin-guide/mm/zswap.html),
[NVIDIA UMA reporting caveats](https://docs.nvidia.com/dgx/dgx-spark/known-issues.html),
[Spark hardware/OS](https://docs.nvidia.com/dgx/dgx-spark-porting-guide/overview.html).

## Next optimizations, not silently enabled

1. **Compact FP8 KV + DCP2:** a separate community runtime removes unused NoPE
   RoPE storage (656 → 528 bytes per target MLA entry), quantizes the sparse
   indexer, and shards target cache across both ranks. Its reported 4.6–4.7M
   logical-token pool is not a forecast for this cluster. Use the efficiency
   gain to preserve host reserves, not copy its 0.87 utilization. These are
   coupled cache/backend/allocator changes requiring an isolated image pilot.
2. **Quantized DFlash / drafter graphs:** potentially smaller/faster drafting;
   require acceptance, output, recurrent-state and concurrency tests. A change
   in drafter precision is not equivalent to quantizing the target, but the
   actual speculative implementation still needs correctness validation.
3. **Dense FP8 (`dense,kda`):** Mia reports extra decode speed and less target
   weight memory, but it changes target numerics; no full quality panel in the
   recipe. Keep it separate from the requested lower-risk adaptive change.
4. **Decode-first prefill scheduling:** useful for subagent/chat tail latency
   during long prefills, distinct from adaptive speculative verification.

Primary evidence: [Mia pinned recipe](https://github.com/MiaAI-Lab/GLM-5.3-Flash-EXL3-2x-DGX-Sparks/tree/1caea9a10b26ae93b88d08e82d1e7abb0dc45a42),
[compact FP8/DCP2 implementation](https://github.com/coolbho3k/GLM-5.3-Flash-NVFP4-DFlash2-2x-DGX-Spark/blob/ab1102a8fd2c8a7102bdbfcda0f1402e37504073/docs/EXL3-FP8-DCP2.md),
[author's field report](https://forums.developer.nvidia.com/t/glm-5-3-flash-on-2x-dgx-spark-4-7m-token-kv-cache-with-fast-exl3-serving/382486).
Those external benchmarks are not matched to our corpus or evidence of unchanged
general model quality. Existing fused MoE, right-sized workspaces, prefix cache,
FP8 KV, dual-rail RDMA and DFlash are already enabled, not new speedups.

The linked repository's name says NVFP4, but its recommended profile is **EXL3
target weights with FP8 KV**. Its optional FP4 KV profile reports about 7.8M
logical tokens versus 4.6–4.7M for FP8, with a precision tradeoff and lower C6
aggregate throughput in its table (48.3 versus 64.4 tokens/s). NVFP4 weights
and NVFP4 KV are independent choices; neither nominal bit width alone nor the
repository name proves faster serving. The author recommends EXL3 weights on
this hardware and says the NVFP4 weight path has received less speed tuning.

Port this as a separately pinned image/profile, not a few environment flags:
NoPE layout, indexer, page alignment, DCP coordinates and recurrent KDA replay
must agree. Keep the Kubernetes host-network/RDMA, paired startup and local
models pattern, and reserve explicit cache bytes. Kubernetes is not an
intrinsic barrier to these runtime optimizations. The target checkpoint pin
matches the existing EXL3 download, so a full target download is not required.
Use the measured cache-efficiency gain first to recover companion headroom,
then qualify larger contexts, concurrency and long-context quality. The
external million-token retry reused prefix cache; it is not a successful cold
million-token prefill benchmark. No compact-cache image was deployed here.

## Abliteration artifact provenance

`scripts/ai/ablit/download.py` fetches only layers 15–45 `o_proj` tensors from
`dealignai/GLM-5.3-Flash-UNCENSORED-NVFP4` revision
`f75389c0919bd6d3abd4f08c7a0f22545edc95d7`, using validated HTTP ranges.
Both hosts have the same 31 hash-validated BF16 tensors under
`/var/lib/ai/models/GLM-5.3-Flash-ablit/transplant`. The launch-time validator
checks the pinned donor, complete layer set, sizes and hashes before rendezvous.
Runtime mounts are read-only. `ABLIT=0` restores stock weights on the next
coordinated pair restart. The donor card warns that low effort deliberately
retains some refusals; this is not a guarantee of any particular response.

The edit replaces existing tensors: the 2.5 GiB artifact download is not an
extra permanent 2.5 GiB GPU model on each host. Loading/copying the donor does
have transient CPU/GPU costs, which need inclusion in restart observations.
