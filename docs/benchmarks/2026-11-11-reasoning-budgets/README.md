# DeepSeek reasoning and output limits — 2026-11-11

Follow-up: the later SAT retry exposed repeated fresh budgets in OpenWebUI's
native tool loop. See `../2026-11-11-turn-budget/` for the cumulative reply-budget
fix. The single-call measurements below remain valid; they did not qualify that
UI orchestration path.

The selected profiles are active through the production gateway and Kagent.
Desired state was committed in `c28f6fc`; no model reload was needed. Both
TensorFold ranks remained ready with zero restarts. See `cluster-health.json`.

| Request profile | Effort | Thinking budget | Total generated tokens |
| --- | --- | ---: | ---: |
| OpenWebUI / gateway default | high | 32,768 | 131,072 |
| Normal Kagent model turn | high | 16,384 | 65,536 |
| Extended Kagent turn | high | 32,768 | 131,072 |

Total includes reasoning and the answer. These are ceilings, not target answer
lengths. Explicit shorter client limits are honored and get a smaller thinking
default. Explicit thinking budgets up to 65,536 are allowed when they leave
answer room. Tiny probes disable thinking. The native engine closes the think
block at the budget; usage can count its closing marker one token beyond it.

Kagent's existing agents use the normal profile. An Agent can reference
`deepseek-extended-model-config` through GitOps for the extended profile; direct
agent-proxy clients can explicitly request `max_tokens: 131072`. The ordinary
gateway default does not overwrite an explicit lower client limit. OpenWebUI's
saved global model parameters were empty when checked, and its default model
was DeepSeek. The native launcher's 32K fallback still applies to direct admin
calls that bypass the gateway and omit their own limits.

## What passed

- Seven gateway policy unit tests and seven agent-boundary tests, including
  invalid budgets, auth and stream disconnect handling. Kustomize rendering
  passed before rollout. An isolated instance of the pinned LiteLLM image passed
  seven synthetic-backend forwarding/rejection cases (`policy-preview.json`).
- Live gateway and agent requests accepted the defaults and explicit 128K
  allowance; forced 64-token thinking caps returned answers with 65 reported
  reasoning tokens; allowances above 128K were rejected with HTTP 400.
  High-effort streamed tool calls and a tool-result continuation passed
  (`live-policy.json`).
- All 16 short-input requests using the normal agent profile completed in
  47.87 seconds, with 7,982 generated tokens in total. Native metrics confirmed
  all 16 active together (`live-concurrency-metrics.json`). This was a protocol
  and scheduling check, not a clean speed comparison or a large-context test.
- The actual Kagent assistant produced a topological-sort implementation in
  31.76 seconds. After reviewing its saved code, an external local runner checked
  all 4,096 directed graphs on four distinct nodes, plus missing prerequisites,
  self-cycles, duplicate edges and empty input. All passed and input was preserved.
- The actual Kagent researcher completed in 22.47 seconds using research context,
  one public search and two URL fetches. Its two cited facts were independently
  checked against the [official Python release page](https://www.python.org/downloads/release/python-3140/)
  and [macOS documentation](https://docs.python.org/3.14/using/mac.html).
  See `kagent-research-check.json` for the narrow task and tool evidence.

## The original SAT failure

The original chat exhausted a shared 32,768-token completion allowance entirely
on reasoning and returned no answer. The backend remained healthy. A separate
thinking cap was absent. A small synthetic control reproduced this failure:
1,024 total tokens, no thinking cap, `finish_reason=length`, no answer. Adding
64- or 512-token caps made the same fixture deliver final text.

The authorized private paper and question were reconstructed with a different
retrieval wrapper, giving 14,007 input tokens versus the original 21,305. Both
new profiles produced Rust code answers:

| Profile | Reported reasoning | Answer tokens | Time to answer start | Total time |
| --- | ---: | ---: | ---: | ---: |
| 32K thinking / 128K total | 23,397 | 4,229 | 323.65s | 368.53s |
| 16K thinking / 64K total | 16,385 | 5,032 | 237.89s | 295.82s |

The 16K run exercised forced closure; the 32K run stopped thinking naturally.
These are answer-delivery checks, not a controlled accuracy comparison. The
Rust answers were not compiled or graded. Private prompts, paper, reasoning and
answers remain outside Git; `sat-redacted-results.json` retains hashes, counts
and timings. Synthetic fixtures and public-source results are saved here.

## Context, concurrency and remaining limits

The 1,048,576-token window includes input and output: a 128K output allowance
leaves at most 917,504 input tokens (896 Ki tokens), before template overhead.
The shared pool has 4,227,072 positions. The engine reserves the requested full
output allowance during admission, with alignment overhead; larger allowances
can therefore reduce concurrency even when an answer ends early. See the
[pinned recipe's memory documentation](https://github.com/MiaAI-Lab/DeepSeek-v4.1-Flash-1017-2x-DGX-Sparks/blob/c7f2b85100f0a7b099c92a4e21825e30d93c9c51/docs/memory-and-safety.md).

For illustration, 16 requests with 128K input and 64K output allowances need
about 3,178,496 aligned positions. Raising every output allowance to 128K would
consume the entire configured pool in this estimate, leaving no placement
slack. This is arithmetic, not a new residency qualification. Prior maximum
context results in `../2026-11-10-deepseek41/qualification.json` used small
completion allowances; their guarantees do not automatically carry over.

The latest tests accepted a 128K allowance but did not generate a full 128K
completion, or test hour-long streams. Existing configured timeouts include
30 minutes at Kagent's auth upstream, one hour at its model client, and 3,660
seconds at OpenWebUI. Long responses under sustained concurrency need further
timeout and latency qualification. Per-turn budgets do not limit an entire
multi-turn agent run.

Kagent's usage extension reports zero reasoning tokens even while native logs
confirm `thinking=True effort=high`. Native usage supplies the budget measurements
in these tests. Kagent's shell and file-search tools remain disabled: the coding
check qualifies generation, not autonomous repository editing and execution.
Constrained JSON response formats remain unsupported by the native backend.

The disposable policy-preview Job and ConfigMap were removed. Only the two
synthetic Kagent test sessions were deleted through its application API after
saving evidence (`kagent-session-cleanup.json`). No user conversations were
changed, and persistent infrastructure changes were made through GitOps.

## Reuse

`scripts/ai/bench/budget-live-smoke.py` runs through stdin inside the model-proxy
pod, taking keys from its existing environment. It emits only synthetic metrics.
`reasoning-run.py` streams a saved request with a credential supplied via an
environment variable and writes its result with mode 0600. Treat those saved
results as private when the prompt is private. `budget-policy-preview.py` needs
the disposable loopback-backend preview setup; it does not target the live model.

The two `kagent-*-request.json` files preserve the actual A2A prompts. The coding
response's reviewed Python was saved as `kagent-coding-output.py`; reproduce its
functional check with `scripts/ai/bench/validate-kagent-coding.py` and that path.
This external runner executes the supplied Python file and is not a sandbox.
