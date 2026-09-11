# GLM compact-cache experiments (2026-09-11 UTC)

Goal: maximize useful speed with **at least 2 million shared tokens** and a
512K or 1M per-agent cap. The user clarified that this is aggregate capacity,
not a two-million-token single request. Preserve model quality and headroom
for future Jellyfin/Immich-ML. Those companion workloads are not yet relocated.

## Control

Existing Mia adaptive/transplant configuration: 500K per-request ceiling,
523,041 logical pool tokens, 11.5 GiB KV/rank. Image
`sha256:1e9621dbb02f946eff88d9ef5247dc0cdd5fe653f280b4a8e3833d92e8a5328c`.
Old manifests and image remain available through `6253133` and Git history.

A new low-effort baseline ran 01:12:59–01:17:53 UTC, after builds/probes stopped.
Same fixed eight-task corpus, two repetitions each at C1/C4, temperature zero,
4096 output cap. All 16 JSON checks passed, no outputs truncated. Prose still
requires review; this is not an intelligence leaderboard.

| Repeat | C1 native output | C1 task wall time | C4 native output | C4 task wall time |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2,153 | 82.872 s | 2,159 | 59.586 s |
| 2 | 2,267 | 90.102 s | 2,162 | 55.596 s |

C1 reasoning/final-answer retokenized counts were 236/1901 and 420/1831.
Native totals include delimiters and are not identical to those channel sums.
Do not credit shorter output as a pure decode-throughput improvement.

Baseline receipts: [benchmark directory](benchmarks/2026-09-11/glm-compact/).
The new distributed revision-retrieval fixture also passed at 32,000 input
tokens on this control. That quality-only check overlapped image preparation;
its timing is not used as a speed comparison.

## Initial compact candidate (not yet qualified)

[Pinned pilot/build details](../scripts/ai/pilots/glm-compact/README.md).
EXL3 target unchanged on disk; abliteration off for stock-target comparison.
Compact FP8 cache/indexer, TP2/DCP2, MXFP8 draft, compact KDA replay, adaptive
verification and decode-first scheduling. Start with **8 GiB KV per rank**,
one-million-token per-request maximum, six sequences, drafter-only graphs.
Dense FP8 is off; selective C1 target graphs and dense FP8 are separate candidates.

The image built and passed upstream static tests; registry ARM64 digest is
`sha256:b8af0fdc7aeb46815e0cca981b8d0005f707b7efda9bcb4f2d8b62a63114d9d1`.
The cache writer matched its PyTorch reference, and all six MXFP8 drafter
linear geometries matched eager outputs exactly during CUDA graph replay.
With the old target still loaded, initial probes hit CUDA allocation errors,
including recurrent replay before arithmetic. No serving pod restarted and
the probe's cgroup reported zero OOM/max events. The pair was stopped through
GitOps in `430615c` for an isolated recurrent-state test, not declared a pass.

With the old pair fully stopped, the GLM recurrent-state test passed exactly:
all six reported output/state max-absolute differences were **0.0** across
two steps, accepted lengths `[1,5]` then `[8,3]`. This confirms the isolated
kernel/replay path, not full-model quality. Temporary GPU probe pods were
removed before starting the compact pair.

Acceptance requires measured pool size, repeated matched timing/volume/answer
checks, long-context quality, four simultaneously active ~510K contexts with
no KV preemptions, and post-load vision/tool checks. Cached results must be
distinguished from cold prefill. Keep unsuccessful attempts in the record.
