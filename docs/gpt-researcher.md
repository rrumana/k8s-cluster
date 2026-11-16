# GPT Researcher

[research.rcrumana.xyz](https://research.rcrumana.xyz) runs upstream
[GPT Researcher v3.8.0](https://github.com/assafelovic/gpt-researcher/releases/tag/v3.8.0)
behind owner-only Authentik sign-in. Select **Deep Research** in its built-in UI,
enter a question, and follow the streamed progress. Reports can be downloaded as
Markdown, PDF or Word. The upstream application is unmodified.

```mermaid
flowchart LR
    browser[Browser] --> auth[Authentik / ingress]
    auth --> gptr[GPT Researcher]
    gptr --> gateway[LiteLLM] --> model[TensorFold / DeepSeek V4.1]
    gptr --> search[Existing SearXNG]
    gptr --> web[Public source pages]
    gptr --> files[CephFS reports / documents]
```

This route does not use Temporal, Kagent agents, the custom research API, PostgreSQL
or a vector database. SearXNG is shared with the existing research setup, so its
provider availability and relevance still affect both approaches.

## Configuration

[Manifests](../cluster/apps/ai/gpt-researcher/) deploy one backend replica and one
worker in `ai`. The official image is mirrored to Harbor and pinned by digest;
[vendored deployment references](../cluster/apps/ai/gpt-researcher/vendor/upstream.lock.json)
record the release commit, image digests and upstream file hashes.

[config.env](../cluster/apps/ai/gpt-researcher/config.env) connects all three upstream
LLM roles directly to `llm-gateway` using `DeepSeek-V4.1-Flash-1017`. The credential
comes from the existing Vault-backed `vllm-shared-secret`, as with Open WebUI;
this is the shared LiteLLM master credential, not a separate scoped key.
Linkerd authorizes the application's service account to call the gateway.

Retrieval uses native `searx` against
`kagent-search.agent-research.svc.cluster.local:8080`, followed by the upstream
`bs` scraper. Local keyword filtering requires no embedding or paid search API.
Deep Research retains upstream defaults: breadth 3, depth 2 and concurrency 4.
`TOTAL_WORDS` remains the upstream 1,200-word minimum requested in the prompt, not
a hard length limit. `SMART_TOKEN_LIMIT=32768` sets the writer's total generation
allowance, including reasoning. The shared gateway allocates up to 16,384 of those
tokens to thinking. No custom planner, reviewer, budget controller or research
prompts are added.

## Storage and operation

`gpt-researcher-data` persists generated files, uploaded documents and the JSON report
index under `/usr/src/app/outputs`. The lightweight UI also keeps browser-local
history and supports export/import. Logs and caches are ephemeral.

Runs execute in the application process. Keep the research tab connected: closing
its WebSocket cancels the run, and a restart interrupts in-flight work.
Completed files persist. Keep one replica/worker because the upstream JSON index
has a process-local lock. The Deployment uses `Recreate` for upgrades.

Argo application `gpt-researcher` manages the workload. Check its readiness, the
owner sign-in route, WebSocket progress, shared model gateway and SearXNG when
diagnosing a failed run. Update the upstream version and mirrored digest together;
retain the Apache-2.0 license and release provenance under `vendor/`.
