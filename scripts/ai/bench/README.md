# Matched dual-Spark recipe comparison

Eight fixed, synthetic tasks in `corpus.json`: four prose tasks with human
rubrics and four unconstrained JSON tasks with exact expected answers. No
private repository contents, external tools, or network knowledge are required.
Do not interpret this small corpus as an intelligence leaderboard or a complete
agentic coding evaluation. In particular it does not test actual tool execution,
vision, multi-turn repair, or long-context retrieval.

Order: existing GLM-5.3 Flash EXL3/DFlash2, DeepSeek V4 Flash **Vision-Exp**,
then Qwen3.8 Flash Next. Keep all weights and previous image pins for rollback.
Model choice remains with the user after reviewing the measurements and answers.

## Protocol

- Same corpus bytes, temperature 0, top-p 1, total output cap 4096 tokens.
- One unscored warmup; prefix caching stays enabled. A deterministic opaque
  system marker differs per profile/concurrency/repetition to prevent reuse
  across conditions while remaining identical across recipes.
- Each profile runs the eight tasks at concurrency 1, then in two batches of 4.
  This is eight distinct requests per condition, not eight copies of one cached
  prompt. Prose and JSON batches are separate.
- Profiles: thinking off, low effort, high effort, high effort with a 512-token
  reasoning cap, high effort with a 2048-token reasoning cap. Qwen maps the
  shared `high` label to its actual `xhigh` setting. These effort names do not
  represent equal compute budgets across models.
- `thinking_token_budget` is separate from the shared total `max_tokens` cap.
  Rejected/ignored/unsupported controls must be reported, never silently
  relabeled as working caps. DeepSeek needs its optional upstream GPU budget
  patch. Validate it with live probes before treating budget results as valid.
- Preserve SSE chunk timings and complete answers. SSE chunks are **not**
  assumed to equal tokens, especially with speculative decoding. Native total
  token usage supplies total throughput; tokenizing returned reasoning/final
  strings supplies explicitly estimated channel counts/rates when native
  breakdowns are unavailable. Counts can differ by delimiters/token boundaries.
- Report first streamed token, first final-answer token, total latency,
  completion/reasoning/answer token counts, individual decode rates, and actual
  batch wall-clock throughput. Never add per-stream decode rates and call the
  result batch throughput. The client decode interval excludes prompt time but
  remains approximate at stream/chunk boundaries.
- Count `finish_reason=length`, missing final answers, transport failures, and
  invalid/wrong JSON separately. A short wrong answer is not a performance win.
  High effort exhausting the total cap is an observed failure under that cap,
  not proof that the model is incapable of the task with a larger allowance.
- Observe host MemAvailable, swap-in/out counters, memory pressure, GPU activity,
  temperature and power. Do not run image builds/downloads during timed passes.
- First pass uses one repetition. Repeat promising profiles before interpreting
  small differences or deciding on a production configuration.

## Running

The runner never changes deployments, obtains credentials, or starts tunnels.
Use a loopback SSH forward to the currently active Spark API:

```bash
ssh -N -L127.0.0.1:18000:192.168.1.19:8000 rcrumana@192.168.1.19
```

Supply `VLLM_API_KEY` in the environment, not command-line arguments or logs.
`VLLM_MODEL` is optional; `/v1/models` supplies the default. Review the plan
without `--execute` first. Existing output directories cannot be overwritten.

```bash
node --test scripts/ai/bench/run.test.mjs
node scripts/ai/bench/run.mjs --recipe glm
node scripts/ai/bench/run.mjs --recipe glm --output /tmp/ai-comparison/glm --execute
node scripts/ai/bench/observe.mjs /tmp/ai-comparison/glm-hosts.jsonl
node scripts/ai/bench/summarize.mjs /tmp/ai-comparison/glm
```

For an additional run named `qwen-repeat`, pass `--family qwen` so actual API
effort names remain correct. Optional selectors: `--profiles off,low,high`,
`--cases json-schedule`, `--concurrency 1,4`, `--repeats 2`, `--max-tokens 4096`.
`--revision` records the immutable recipe source in the run manifest; image,
model, and deployment pins belong in the accompanying operator receipt.

Streaming uses native Node HTTP with the requested total deadline; `fetch`'s
separate 300-second body-idle timeout can abort long cold prefills even when
an AbortSignal specifies a longer deadline. Redirects remain forbidden.
For capacity tests, `VLLM_CAPACITY_PREFIX_TAG` supplies an optional recorded
prefix marker. Change it after an interrupted prefill to test a new uncached
prefix; leave it identical for an intentional warm repeat. Kernel caches can
still be warm, so describe these as cold/warm *prefix* tests, not cold boots.

Pilot build/download/launch helpers live under `../pilots/`. They do not
activate themselves or silently change the production model. Temporary GitOps
changes used to park/replace the serving pair must be reverted after testing.

## Companion checks

`context.mjs <family> <new-directory> --execute` repeats the event-reduction
question after fixed amounts of irrelevant text, once cold and once with the
exact same prefix. Native prompt-token counts are recorded; the bytes, not
tokenizer-specific padding, are identical across models. These checks are
separate from the eight-task score and do not establish general retrieval quality.

`vision.mjs <family> <new-result.json> --execute` asks for the colors of two
synthetic PNG images. It verifies basic multi-image input and the answer, not
OCR, document understanding, or vision quality. Both helpers use the same
loopback endpoint and environment-only API credential as the main runner.

`export.mjs <run-directory> <new-result.json>` exports text or context receipts
without their duplicate SSE chunks. `host-summary.mjs <samples.jsonl>
<start-ISO> <end-ISO> <verified-page-bytes> [new-result.json]` summarizes only the
requested interval. Verify page size on the hosts with `getconf PAGESIZE`;
exclude shutdown and download intervals from inference headroom summaries.

`review.mjs <run-directory> low-c1-r1 <new-review.md>` renders all eight task
questions, rubrics, answers, returned reasoning, and receipts for human review
of one condition. It does not assign an automated prose-quality score.

`capacity.mjs <family> <target-prompt-tokens> <new-result.json> --execute`
qualifies one near-window request using the same event-reduction question.
It sizes irrelevant padding with the active tokenizer, leaves 2048 tokens for
completion, and checks both the answer and actual native prompt count. Unlike
`context.mjs`, this is **not** a byte-identical cross-model speed comparison:
its purpose is to verify usable capacity near each configured window. A pass
does not establish broad long-context reasoning or retrieval quality.

Offline checks for the helpers and checkpoint preparation:

```bash
node --test scripts/ai/bench/run.test.mjs scripts/ai/bench/capacity.test.mjs scripts/ai/pilots/download-model.test.mjs
```
