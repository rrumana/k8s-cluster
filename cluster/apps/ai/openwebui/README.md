# DeepSeek reply budget overlay

The gateway's `thinking_budget` bounds one model generation. OpenWebUI's native
tool loop starts another generation for every continuation, so that cap alone
does not bound a user-visible reply. The UI now carries a cumulative reply budget
through this loop: 32,768 reasoning tokens and 131,072 total generated tokens by
default, honoring explicit smaller limits. The UI explicitly requests native
streamed usage before calling LiteLLM; a gateway callback alone is too late to
make LiteLLM include usage in its client stream. The gateway also requests it
upstream. The UI uses its additive canonical `output_tokens` and additive
reasoning details, rather than the latest-call `completion_tokens` alias.

Before another tool round, exhaustion or incomplete usage causes one final
synthesis call with thinking and tools disabled. Pending tool calls get explicit
not-executed results, preserving call/result pairing. The final call receives the
remaining output allowance. If the output allowance is exhausted, final inference
fails, or the model returns tools instead of an answer, a deterministic, honest
limit notice supplies visible final text. A difficult task is not declared solved
merely because it has reached its budget.

Two additional guards trigger that same final synthesis: twelve tool rounds, or
900 seconds since the streaming handler began. The time guard is checked between
model/tool steps; it is not a hard timer interrupting an in-flight generation,
prefill or tool. Existing HTTP timeouts still apply. Budgets belong to one handler
and are never shared across users or stored in a gateway cache. This applies to
the DeepSeek native streaming tool loop; Kagent's separate agent-run semantics
and delegated subagent accounting are unchanged.

`patch-middleware.py` applies a small overlay to the exact pinned upstream
middleware source. An init container writes the patched file to an emptyDir;
the application mounts that file and `turn_budget.py` read-only. No image or
database migration is needed for this change. The SHA-256 check deliberately
fails if upstream changes: review the overlay and requalify it when changing the
OpenWebUI image. The migration guard's existing image-change process still applies.

Validation:

```bash
python3 -m unittest discover -s cluster/apps/ai/openwebui -p test_turn_budget.py
```

`scripts/ai/bench/webui-budget-integration.py` runs eight synthetic scenarios
against the actual patched upstream streaming orchestrator inside its pinned
image. Its launcher supplies the helper and patched source strings; every model
and tool response is a fixture. `webui-budget-live.py` exercises that orchestrator
against the real gateway/model using a subprocess-local short round guard and a
synthetic echo tool. It writes no saved chats and uses the existing pod key without
printing it. Private prompts and generated output must remain outside Git.

See `docs/benchmarks/2026-11-11-turn-budget/` for the original failure diagnosis
and receipts. The earlier single-call cap tests remain valid, but did not qualify
OpenWebUI's repeated tool continuations.
