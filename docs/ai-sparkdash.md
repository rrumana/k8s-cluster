# SparkDash benchmark audit and bounded two-Spark protocol

This repository does not deploy SparkDash. It provides a deliberately small
headless runner for an existing, operator-created localhost vLLM port forward.
It was audited against upstream commit
`b950136dbdf26f0bf3f930379ca0e18ceb5c6e9e` (the GitHub `HEAD` resolved on
2026-09-10). The wrapper pins and verifies that commit before any test can run.

## What upstream provides

SparkDash is a React/Express monitoring dashboard, not a documented standalone
benchmark CLI. Its server-side `DecodeBench` and `PrefillBench` modules use an
OpenAI-compatible streaming `/v1/chat/completions` endpoint. Decode supports
structured/prose/code/JSON and allowed concurrency includes 1 and 4; its default
is 400 output tokens. Prefill makes a unique-prefix prompt per size and reports
`prompt_tokens / TTFT`; upstream permits sizes from 1k to 300k.

The upstream benchmark path is coupled to the full dashboard/server: it persists
history, can resolve direct LAN endpoints, and falls back to creating an SSH
tunnel for remote loopback services. That is intentionally not used here. There
is no upstream Python benchmark command to reuse.

## Safe operating boundary

`scripts/ai/sparkdash-bench.sh` does not install packages, start the web app,
deploy Kubernetes resources, run remote agents, invoke `kubectl`, create SSH
tunnels, copy a private key, or contact a non-loopback benchmark endpoint.

Run its provenance fetch explicitly (this is the only GitHub network action):

```bash
scripts/ai/sparkdash-bench.sh fetch-source
```

Create the port forward separately with an existing, authorized SSH identity;
do not copy a key into this repository or pass `-i` a copied key. For example,
with the endpoint already bound to loopback on the selected vLLM host:

```bash
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 operator@two-spark-vllm-host
```

In another terminal, set the token only as an environment variable (never on a
command line or in a shell trace). The wrapper accepts only `http://127.0.0.1`,
`http://localhost`, or `http://[::1]`, with no URL path; it redacts the target in
the result and never writes request headers, prompts, or the API key.

```bash
export VLLM_API_KEY='…'
export VLLM_BASE_URL='http://127.0.0.1:8000'
export VLLM_MODEL='the-served-model-id' # optional if /v1/models supplies one
scripts/ai/sparkdash-bench.sh run baseline --execute
```

The exact `--execute` is required. Without it, the command exits before making
any benchmark request. Results are JSON mode `0600` under `artifacts/ai-bench/`
by default; change only the output directory through `SPARKDASH_BENCH_OUT_DIR`.

## Two-Spark test matrix

Run the same phase separately through a port forward to each topology under
test (for example, each independent server versus the intended two-Spark serving
configuration). Record vLLM version, model/revision, tensor/pipeline parallel
settings, GPU clocks/power policy, and whether another workload was present.

| Phase | Requests | Limit and purpose |
| --- | --- | --- |
| `baseline` | 1k and 8k prefill, each first-observed then warm-repeat; prose and code decode at concurrency 1 and 4 | No prompt target exceeds 8k; decode requests cap at 400 tokens. |
| `extended` | 64k prefill, first-observed then warm-repeat | A separate explicit action; do not run until the baseline is reviewed. |

```bash
scripts/ai/sparkdash-bench.sh run extended --execute
```

The runner has a fixed five-minute per-request timeout. Thinking is explicitly
disabled to measure visible prose/code rather than the server's default reasoning
mode. It returns a nonzero exit status if any measured request fails and still
writes the redacted report. `baseline` makes four short prefill requests and
four decode waves (two at concurrency 1, two at 4).
`extended` makes two sequential 64k prefill requests. It has no loops over
models, no automatic retries, no 300k sweep, and no GPU stress mode.

## Measurement interpretation

The reported prefill rate is server-reported `usage.prompt_tokens` divided by
client-observed time to the first streamed token. The input length is only an
approximate target; use `prompt_tokens` in the JSON for comparisons. The decode
rate is `(usage.completion_tokens - 1)` divided by the interval from first to
last streamed content/reasoning token. It is per stream; the aggregate is a sum
of successful stream rates, not a server-side throughput counter.

“First-observed” is not a true cold-start measurement: the runner does not
restart vLLM, clear KV cache, unload weights, or reset JIT compilation. It is
the first measured request in that local test process; “warm-repeat” follows it.
Treat cross-run differences as affected by prefix caching, scheduler state,
client timing, network forwarding, tokenization, EOS behavior, and vLLM metrics
semantics. For a true cold comparison, an operator must separately define and
approve the server lifecycle procedure.

## Risks deliberately left out

SparkDash's full app contains SSH collection/tunneling, privileged Docker host
metrics, configurable remote targets, state persistence, and UI actions. None
of those are required for this protocol. Keep its dashboard loopback-only if it
is evaluated separately; do not expose it publicly without authenticated TLS.

The local wrapper still sends inference prompts and uses a bearer credential, so
run it only from a trusted operator machine, avoid `set -x`, protect the output
directory, and revoke a token that is accidentally exposed. A local port forward
only protects the transport path; it does not make a loaded production GPU or
model safe to benchmark without the workload owner's scheduling approval.
