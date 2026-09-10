# Dual-Spark recipe comparison — in progress

User-requested order: current GLM-5.3 Flash, DeepSeek V4 Flash Vision-Exp,
Qwen3.8 Flash Next. No final model has been selected. Preserve all checkpoints
and restore the existing GLM service after the tests pending the user's decision.

The [fixed corpus](../../../scripts/ai/bench/corpus.json) has four prose and
four exact-answer JSON questions. The [protocol](../../../scripts/ai/bench/README.md)
documents cache behavior, concurrency, token accounting, and limitations.
These short synthetic tests are not an intelligence leaderboard or a complete
coding-agent evaluation. Prose quality needs rubric review; JSON is not grammar
constrained. All timing includes the returned answer's actual length, and
truncated output must not count as success.

## GLM baseline

Image: `harbor.rcrumana.xyz/apps-private/vllm-glm53:exl3-1caea9a@sha256:09b431327c7b0dd937124a3ee8f13893d10ec2511052deeb3e68ed5b3cab7e26`.
Recipe `1caea9a10b26ae93b88d08e82d1e7abb0dc45a42`; EXL3 target, DFlash2 k7
draft TP2, FP8 KV, 131072 context ceiling, four sequences, utilization .82.
The target/draft checkpoint revisions remain pinned in the rank manifests.

Completed 80 main requests (8 cases × 5 requested profiles × concurrency 1/4),
plus 16 requests with a tighter requested 64-token reasoning cap. All returned
normally with no `length` termination. No model/pod restart during the pass.

| Actual control | JSON correct at C1 | JSON correct at C4 |
|---|---:|---:|
| Thinking off | 1/4 | 1/4 |
| Low effort | 4/4 | 4/4 |
| High effort | 4/4 | 4/4 |

Prose-only medians (four tasks per row):

| Control | Concurrent requests | Approximate per-stream decode | End-to-end latency |
|---|---:|---:|---:|
| Off | 1 | 22.79 tok/s | 16.64 s |
| Low | 1 | 23.55 tok/s | 20.56 s |
| High | 1 | 23.58 tok/s | 23.11 s |
| Off | 4 | 12.27 tok/s | 43.44 s |
| Low | 4 | 12.73 tok/s | 35.48 s |
| High | 4 | 12.21 tok/s | 43.34 s |

Rates count total generated tokens, including reasoning, over the client-observed
decode interval. Speculative chunks make these estimates, not exact kernel rates.
Do not mix the much faster, shorter JSON answers into a prose-speed headline.
Answer lengths differ, so latency changes are not purely reasoning overhead.
The first pass suggests effort changes generation length more than prose decode
speed; repetitions are needed before interpreting the smaller differences.
Exact JSON success does not grade prose: several prose responses missed their
requested word ranges, and one low-effort incident update invented an on-call
notification and an assurance of no data corruption absent from the supplied facts.

**Numeric reasoning caps are not qualified on this current GLM deployment.**
The API accepted `thinking_token_budget`, but the 64-token probe produced
151–319 retokenized reasoning tokens on several questions. That discrepancy
cannot be explained by ordinary token-boundary estimation. The requested
512/2048 profiles therefore must not be interpreted as evidence of working
hard limits or as an isolated budget-effect experiment. Profile-specific
opaque cache markers also change the prompt slightly; small quality/speed
differences need repetitions, not causal claims from one pass.

A separate [zero-budget probe](glm-zero.json) returned nonempty reasoning
(96 retokenized tokens) despite `thinking_token_budget: 0`, confirming that
the current numeric-control path is not enforcing the requested limit.

- [Main answers and metrics](glm.json)
- [Readable low-effort, single-request answer transcript](glm-low-review.md)
- [Tight-cap diagnostic answers and metrics](glm-tight.json)
- Raw SSE receipts and host samples: `/tmp/ai-comparison-20260910/` on the
  operator workstation; export scripts strip SSE chunks for the checked-in data.

All six long-input companion requests correctly reduced the event log. Input
bytes were fixed across future model runs, rather than padding separately to
each tokenizer's token count. These are repeated irrelevant-background tests,
not a claim of broad long-context reasoning quality.

| Native GLM prompt tokens | First request TTFT | Exact-repeat TTFT |
|---:|---:|---:|
| 12,743 | 8.25 s | 4.16 s |
| 50,056 | 30.98 s | 5.11 s |
| 74,931 | 46.58 s | 2.90 s |

The [context receipts](glm-context.json) preserve the answers and native token
usage. The [host summary](glm-hosts.json) uses 118 samples per host during the
benchmark window, excluding the later shutdown and memory recovery.

| Host | Minimum / median available RAM | Swap occupied, start → end | Swap read / written |
|---|---:|---:|---:|
| spark-1 | 7.15 / 7.78 GiB | 3.938 → 3.931 GiB | 19.91 / 0.004 MiB |
| spark-2 | 9.86 / 10.33 GiB | 2.933 → 2.933 GiB | 0.17 / 0 MiB |

Both kernels use 4096-byte pages, verified with `getconf PAGESIZE`. Memory PSI
`avg10` briefly peaked at 0.79% on spark-1 during the largest cold-input check;
spark-2 remained at zero. These are OS headroom and swap-I/O measurements, not
direct GPU-allocation measurements. Nearly flat swap occupancy is distinct from
zero swap activity. After the serving processes exited, available RAM recovered
to approximately 116 GiB per host.

## Deployment handling

GLM is temporarily parked by setting both GitOps-managed rank replicas to zero
before loading the next coupled model. Model files are never deleted. During
the private benchmark, the public GLM service may be unavailable; no candidate
is silently relabeled as GLM or selected as the user's production default.
Temporary build helpers are operator jobs, not new persistent AI services.
