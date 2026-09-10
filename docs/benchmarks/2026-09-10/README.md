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

## Deployment handling

GLM is temporarily parked by setting both GitOps-managed rank replicas to zero
before loading the next coupled model. Model files are never deleted. During
the private benchmark, the public GLM service may be unavailable; no candidate
is silently relabeled as GLM or selected as the user's production default.
Temporary build helpers are operator jobs, not new persistent AI services.
