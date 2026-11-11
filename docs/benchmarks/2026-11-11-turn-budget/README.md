# OpenWebUI cumulative reply budget — 2026-11-11

The SAT retry exposed a gap in the previous qualification: a 32K native thinking
cap worked for one model request, while OpenWebUI started a fresh allowance on
each automatic tool continuation. Two completed backend generations produced
32,829 and 32,794 tokens; the live snapshot contained three large reasoning
blocks and repeated timestamp/memory-list calls, with no answer. The configured
UI tool-loop limit was 1,024 rounds. Native streamed usage was not requested,
which also prevented reliable cumulative accounting.

The operator stopped only that matching SAT attempt through OpenWebUI's task
API, preserving its partial output. Private source/transcript material remains
under the administration PC's `cluster-migration-state` directory. Only redacted
counts and tool names are recorded in `diagnosis.json`.

The GitOps fix in `a76ce12`:

- Requests native token usage in the UI payload before calling LiteLLM, as well
  as in the gateway callback. A live test showed that changing only the callback
  leaves the client stream without usage: LiteLLM decides whether to include it
  from the original client options. Missing usage already forced safe finalization
  in the first rollout; the UI payload change enables measured cumulative budgets.
- Deducts prior reasoning and output from the next continuation's allowance.
- At the reply budget, rejects pending tools and requests one final answer with
  reasoning and tools disabled. It preserves the original question and completed
  tool results and asks for a useful partial solution with explicit uncertainties.
- Returns an honest limit notice if final synthesis fails, returns only tools,
  or has no remaining output budget. This guarantees visible termination, not a
  correct solution to an arbitrarily difficult problem.
- Applies additional guards of twelve tool rounds and 900 seconds checked
  between steps. The time guard does not interrupt an active model/tool step.

Default chat limits remain 32,768 reasoning / 131,072 total output, now cumulative
across automatic continuations. Kagent remains 16K/64K per normal model turn and
32K/128K for extended turns. This change does not impose a cumulative whole-run
budget on Kagent or aggregate delegated subagent work.

Eight helper unit tests, eight gateway policy tests, and eight regression cases
against the actual upstream UI stream/tool handler passed before rollout. The
regressions cover cumulative accounting, missing usage, tool-round exhaustion,
unexecuted pending tools, a noncompliant final model call, final inference failure,
an empty response, an ordinary response, and an exhausted output allowance.
See `orchestrator-integration.json`. Kustomize rendering and source-change
rejection checks passed. The overlay is locked to the pinned upstream source;
an OpenWebUI image update requires reviewing and requalifying it.

The live probe's saved synthetic SAT question and echo schema are in
`live-request.json`; the echo response is a fixture and does not access real
memory or tools. The deployed live control spent 257 reported reasoning tokens
at a deliberately small 256-token test cap, rejected the pending tool, and
produced 160 final-answer tokens with zero further reasoning. Cumulative usage
was present and correct (`live-response.json`). The pre-deployment check is
retained separately for provenance.

A second deployed control used the previously reconstructed private SAT question
and paper, the same small thinking cap and a synthetic echo schema. It produced
3,853 final-answer tokens with zero final-pass reasoning, finishing in 69.86s;
answer streaming began at 11.11s. This is a forced-finalization test, not a fresh
32K benchmark replay or an accuracy comparison. The private Rust answer is saved
outside Git. `sat-control-redacted.json` retains counts and timings only.

Both deployed UI replicas matched the reviewed helper and patched middleware
hashes. All six serving pods were ready with zero restarts, including the
unchanged model ranks, and all five relevant Argo apps were healthy and synced
(`cluster-health.json`). Final deployed source is committed in `c239e42`.
No broad accuracy score or Rust correctness claim is made by these budget tests.

References: [OpenWebUI native tool-loop behavior](https://docs.openwebui.com/features/extensibility/plugin/tools/),
[Mia's per-request thinking-cap configuration](https://github.com/MiaAI-Lab/DeepSeek-v4.1-Flash-1017-2x-DGX-Sparks/blob/c7f2b85100f0a7b099c92a4e21825e30d93c9c51/docs/configuration.md).
