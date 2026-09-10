# Dual-Spark recipe comparison

User-requested order: current GLM-5.3 Flash, DeepSeek V4 Flash Vision-Exp,
Qwen3.8 Flash Next. All three main matrices are complete. The user requested
leaving Qwen active and skipping further checks; GLM remains parked and all
checkpoints are preserved. No permanent model choice has been made. Qwen's
shutdown had already begun, so it was re-enabled through GitOps at `663604d`.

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

## DeepSeek V4 Flash Vision-Exp

The [immutable pilot pins](pilot-pins.json) identify the recipe, checkpoint,
image, and deliberately conservative runtime settings. Both Sparks validated
their local checkpoint. The complete offline startup patch chain passed before
GPU activation, including the experimental reasoning-budget patch. The live
unauthenticated `/v1/models` check returned 401; authenticated requests worked.

Completed 80 matched requests plus 16 tight-cap diagnostics and three initial
control probes. There were no transport/server failures or pod restarts in
those passes. Three prose requests exhausted the 4096-token total allowance:
the incident update at low/C1, low/C4, and high/C1. Each spent the entire
allowance on reasoning and returned no answer. The traces show repeated
drafting and word counting, not evidence of a parser failure.

| Control | JSON correct at C1 | JSON correct at C4 |
|---|---:|---:|
| Off | 2/4 | 3/4 |
| Low | 4/4 | 4/4 |
| High | 4/4 | 4/4 |
| High + 512 reasoning tokens | 4/4 | 4/4 |
| High + 2048 reasoning tokens | 4/4 | 4/4 |
| High + 64 reasoning tokens | 1/4 | 3/4 |

Prose-only medians, four attempts per condition. Latencies below include
unsuccessful attempts; they are not a successful-task completion score.

| Control | C1 decode tok/s | C1 latency | C4 per-stream decode tok/s | C4 latency |
|---|---:|---:|---:|---:|
| Off | 36.86 | 10.88 s | 18.31 | 25.09 s |
| Low | 51.14 | 61.70 s | 26.22 | 99.50 s |
| High | 42.74 | 24.14 s | 19.87 | 55.89 s |
| High + 512 | 37.06 | 20.24 s | 20.03 | 41.07 s |
| High + 2048 | 37.55 | 21.26 s | 24.66 | 67.30 s |

These total-token decode estimates include reasoning. Speculative acceptance
depends on generated text, so changes in this column do not isolate a change
in kernel speed. Effort names did not monotonically predict output length in
this small pass. The opaque condition markers and single repetition preclude
attributing every timing difference solely to the control value.

Unlike GLM, the DeepSeek budget boundary was observable: the zero-budget probe
returned no reasoning; all 16 tight-cap requests returned 63–64 retokenized
reasoning tokens; the 512/2048 profiles stayed at or below their respective
limits, with several stopping exactly at the boundary. These are retokenized
counts, not a native API reasoning-token breakdown. One 64-token concurrent
request continued its analysis in the **answer** channel after the forced
boundary and failed JSON validation. A reasoning-channel cap is not a guarantee
that the model immediately produces a clean or correct final answer.

Low/C1 prose met the word ranges on two tasks, exceeded one, and returned no
incident answer. The 512/C1 profile met three ranges; its incident update
finished in 16.12 seconds and avoided unsupported assurances, but was only
116 words against the requested 180–240. The fixed greedy sampling and total
allowance differ from published model evaluations; these are measurements of
this deployment/test configuration, not a general intelligence ranking.

- [Main receipts](deepseek.json), [tight-cap receipts](deepseek-tight.json),
  [initial control probes](deepseek-smoke.json).
- Readable answers: [low/C1](deepseek-low-review.md),
  [512-token cap/C1](deepseek-budget512-review.md).

All six [byte-matched context checks](deepseek-context.json) passed:

| Native DeepSeek prompt tokens | First request TTFT | Exact-repeat TTFT |
|---:|---:|---:|
| 13,214 | 8.55 s | 0.36 s |
| 51,962 | 30.41 s | 0.52 s |
| 77,794 | 46.11 s | 0.78 s |

The two-image red/blue vision smoke also passed. It establishes basic native
multi-image functionality, not OCR or broader vision quality.

The runtime reported 80.04 GiB model allocation per rank, approximately
9.54/9.49 GiB available for KV cache, and a 620,320-token KV pool. Its reported
full-window concurrency is 2.37 at 262,144 tokens per request: a four-sequence
scheduler limit does **not** mean four full 256K contexts fit simultaneously.
The near-window check passed at **249,995 prompt tokens**, with 185.06 seconds
cold TTFT and 0.92 seconds on the exact cached repeat (205.48/21.41 seconds
total). This is a capacity check with irrelevant padding, not proof of useful
retrieval or reasoning over a 250K document. Receipts:
[cold](deepseek-capacity250k-cold.json), [warm](deepseek-capacity250k-warm.json),
[vision](deepseek-vision.json).

[Host observations](deepseek-hosts.json), including the near-window check but
excluding model startup/shutdown, show median OS MemAvailable of **14.02 GiB
on spark-1 / 15.97 GiB on spark-2**, with minima **12.75 / 15.10 GiB**.
Swap-out during this interval was only 0.0625 MiB / zero; existing swap
occupancy is not evidence of active thrashing. This leaves more sampled host
headroom than GLM, but not enough to promise an arbitrary background workload
without reserving its memory and retesting.

## Qwen3.8 Flash Next

Pinned image/version: see [pilot pins](pilot-pins.json); the live runtime is
`0.1.dev20073+g8e685d198`. TP2 + expert parallelism, MTP3, FP8 KV, native
262144 context, four sequences, utilization .80. Logical high maps to native
`xhigh`; it is not equal compute to the other models' high setting.

The initial launcher missed NVIDIA's required PLE dtype override. That startup
was deliberately stopped before benchmarking. The corrected launcher derives
and validates the nested FP8 override from the pinned quantization metadata;
both live ranks then confirmed the runtime FP8 PLE method. No weights changed.
Six offline tests cover accepted and conflicting/missing metadata.

The corrected runtime loaded **64.3 GiB model memory per rank**. It reported
30.39/28.49 GiB available for KV cache, a **3,247,531-token pool**, and 12.39x
full-window capacity. Graph capture reported 0.28/0.77 GiB. The configured
four-sequence limit remains the actual scheduler ceiling; these capacity logs
are not a four-long-request load-test result.

Unauthenticated `/v1/models` returned 401. All three [control probes](qwen-smoke.json)
answered the scheduling question correctly: off returned no reasoning,
budget zero returned no reasoning, and budget 64 returned 63 native reasoning
tokens (retokenization agreed). First-use JIT compilation appeared in the smoke logs, so
their latency is diagnostic rather than a headline performance result.

All 80 [main requests](qwen.json) completed without transport/server failures
or pod restarts. All **40 JSON answers were exact**, including thinking off.
Six prose attempts hit the 4096-token total allowance: low incident/C1,
low cache/C4, low incident/C4, high incident/C1, high maintenance/C1, and high
incident/C4. Five returned no final answer, spending the allowance on reasoning;
low cache/C4 spent 3905 tokens on reasoning and returned only a truncated answer.
Manual drafting/word-counting is visible in the incident traces;
this is not evidence of a parser split failure.

Prose-only medians, including unsuccessful attempts:

| Control | C1 decode tok/s | C1 latency | C4 per-stream decode tok/s | C4 latency |
|---|---:|---:|---:|---:|
| Off | 42.99 | 8.46 s | 29.39 | 13.24 s |
| Low | 53.11 | 21.34 s | 42.36 | 64.69 s |
| High (xhigh) | 55.24 | 59.16 s | 38.37 | 71.71 s |
| High + 512 | 53.24 | 15.30 s | 33.63 | 23.90 s |
| High + 2048 | 53.33 | 41.30 s | 37.93 | 61.82 s |

The actual four-request prose-batch total-token throughputs were 97.09, 119.30,
123.97, 110.71, and 133.26 tok/s respectively. These are measured batch-wall-clock
rates, not sums of per-stream rates and not a successful-task throughput score.

Qwen supplies native reasoning-token accounting. Across all main requests,
the 512 profile ranged from 125–511 reasoning tokens and the 2048 profile from
125–2047. Thinking off returned zero throughout. The numeric boundary is
observable, but **forcing it is not a guarantee of a clean final answer**.

Single-request prose rubric review:

- [Off](qwen-off-review.md): three answers met word ranges, but the incident
  invented data-integrity assurances and the maintenance answer omitted several
  operational safeguards. The cache answer was too long and missed the distinction
  between existing swap occupancy and current swap I/O.
- [Low](qwen-low-review.md): three in-range final answers; the incident returned
  none. Cache and maintenance still contained operational overstatements, including
  guaranteed OOM and incorrect anti-affinity/failover reasoning.
- [512](qwen-budget512-review.md): only the cache response was clean, complete,
  and in range. The incident was short. Model choice ended mid-sentence despite
  `finish_reason=stop`. The maintenance answer exposed numbered word-counting
  analysis after the forced boundary; its nominal word count is not a valid answer.
- [2048](qwen-budget2048-review.md): all four final answers were clean, three
  met word ranges, and maintenance improved substantially. The incident was still
  short. The math was correct, but one phrase incorrectly called B's prompt/tool
  overhead larger; the explicit Git-reviewed rollout/rollback requirement was
  still omitted from maintenance.

These are observations from one pass with different opaque condition markers,
not a causal quality score or a general coding-agent ranking. The 2048 pass
resolved the severe 512/C1 leakage/incompleteness in this corpus, at higher latency.
The additional [64-token diagnostic](qwen-tight.json) completed all 16 requests
without transport/control errors, each reporting **63 native reasoning tokens**.
JSON was correct on 2/4 at C1 and 3/4 at C4; the failures were invalid JSON with
continued analysis exposed as answer text. The C1 maintenance response similarly
continued planning/drafting in the answer channel: 2867 answer tokens and 61.19
seconds total despite the 64-token reasoning cap. No total-cap termination is
needed for a response to be unusable. Very early forced termination was worse
than thinking off for these structured tasks.

All six [matched context checks](qwen-context.json) passed:

| Native Qwen prompt tokens | First request TTFT | Exact-repeat TTFT |
|---:|---:|---:|
| 13,257 | 5.51 s | 1.30 s |
| 52,006 | 17.32 s | 3.62 s |
| 77,838 | 24.85 s | 3.94 s |

The [near-window check](qwen-capacity250k-cold.json) passed at **249,993 prompt
tokens**, taking 93.26 seconds cold TTFT / 105.03 seconds total. The exact
[cached repeat](qwen-capacity250k-warm.json) took 2.34 seconds TTFT / 11.48
seconds total and also passed. This is an irrelevant-padding capacity check,
not proof of broad 250K retrieval quality. The [two-image smoke](qwen-vision.json)
passed; its 6.03-second first-use latency is not a vision-performance benchmark.

[Host observations](qwen-hosts.json), excluding startup/shutdown but including
the companion checks, show median MemAvailable **9.32 / 13.17 GiB** on
spark-1 / spark-2, with minima **6.18 / 10.93 GiB**. Swap-out was only
0.0078 / 0.0117 MiB. Smaller weights do not automatically mean more free host
RAM: this Qwen recipe allocates a much larger KV pool than DeepSeek. Reducing
that pool is a plausible way to reserve background-workload RAM, but a smaller
pool has not been load-tested here.

## Comparison at a glance

Thinking-off prose medians isolate one common setting, not equal answer quality:

| Recipe | C1 decode tok/s | C4 per-stream decode tok/s | C1 latency | C4 latency | Off JSON exact |
|---|---:|---:|---:|---:|---:|
| GLM | 22.79 | 12.27 | 16.64 s | 43.44 s | 2/8 |
| DeepSeek | 36.86 | 18.31 | 10.88 s | 25.09 s | 5/8 |
| Qwen | 42.99 | 29.39 | 8.46 s | 13.24 s | 8/8 |

All three scored 8/8 JSON at low effort. Prose instruction/factual failures
remain; the transcripts above matter more than a synthetic intelligence score.
The 240 main requests plus diagnostics show that hosted-provider speed rankings
need not predict this hardware's recipe performance. Qwen led thinking-off prose
decode and cold matched prefill; DeepSeek led the longer cached-repeat TTFTs.
GLM's current numeric budget control was ignored; DeepSeek/Qwen enforced an
observable boundary but could continue analysis in the answer channel after
an aggressive cutoff. Apparent token/s changes do not isolate kernel speed
from output-content/speculative-acceptance effects. One repetition and this
small synthetic corpus are not a coding-agent leaderboard.

GLM remains configured for 131072 context; its new 125K companion capacity
check was skipped at the user's request. DeepSeek and Qwen both passed near
250K checks at their 262144 ceilings. Four short concurrent requests were tested;
four simultaneous full-window requests were **not** qualified.

## Deployment handling

GLM remains parked with both GitOps-managed rank replicas at zero. Qwen is
enabled at the user's request on the private Spark API, served as
`qwen3.8-flash-next`; no candidate was silently relabeled or routed as GLM.
The existing public GLM route therefore remains unavailable pending a separate
frontend/gateway cutover. All checkpoints and image pins are preserved.
The temporary build-helper Job was removed after the builds and tests.
