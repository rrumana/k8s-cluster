# GLM tuning and Spark coexistence (2026-09-10)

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
