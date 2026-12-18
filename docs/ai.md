# AI serving

[Open WebUI](https://chat.rcrumana.xyz) provides authenticated chat through LiteLLM
and the paired TensorFold deployment of `DeepSeek-V4.1-Flash-1214`. Both Spark
machines serve one model together; neither is an independent inference replica.

## Request path

```mermaid
flowchart LR
    browser["Browser"] -->|"HTTPS"| edge["HAProxy ingress"]
    edge -->|"chat.rcrumana.xyz"| chat["Open WebUI<br/>Two Eva replicas"]
    chat -.->|"OIDC login"| identity["Authentik"]
    chat -->|"Authenticated OpenAI API"| gateway["LiteLLM<br/>Two Eva replicas"]
    gateway -->|"Authenticated /v1 API"| rank0["Spark 1<br/>TensorFold rank 0"]
    rank0 <-->|"CX7 RoCE: one model"| rank1["Spark 2<br/>TensorFold rank 1"]
```

Solid arrows show requests and rank communication; the dotted arrow shows login.
Other authorized internal clients use the same gateway. The backend API is not a
public endpoint. Rank zero listens on `192.168.1.19:8888`; clients use the internal
`tensorfold-deepseek41` Service through LiteLLM.

In Open WebUI, select `DeepSeek-V4.1-Flash-1214`. Approved internal OpenAI-compatible
clients use `http://llm-gateway.ai.svc.cluster.local:4000/v1`, the same model ID and
their workload credential; keep its value outside Git and command output.
The gateway also accepts `DeepSeek-V4.1-Flash-1017` as a compatibility alias for 1214.

The deployed engine rejects structured-output options (`response_format` and
`guided_*`). A prompt can request JSON, but callers must validate the result and
handle malformed output; the server does not enforce its shape.

| Service | Configuration | Responsibility |
| --- | --- | --- |
| Open WebUI | [Deployment](../cluster/apps/ai/openwebui/deployment.yaml), [settings](../cluster/apps/ai/openwebui/config.env) | Chat sessions, attachments and user settings |
| LiteLLM | [Routing](../cluster/apps/ai/llm-gateway/config.yaml), [deployment](../cluster/apps/ai/llm-gateway/deployment.yaml) | Authenticated model routing and request budgets |
| TensorFold | [Ranks](../cluster/apps/ai/tensorfold/ranks.yaml), [paired settings](../cluster/apps/ai/tensorfold/kustomization.yaml) | Model loading, inference and shared token capacity |

## Coding clients

Invited Open WebUI users can sign in at [chat.rcrumana.xyz](https://chat.rcrumana.xyz)
and create a personal key under **Settings → Account → API keys**. In a coding
client such as OpenCode, choose an OpenAI-compatible **Chat Completions** provider.

| Client setting | Value |
| --- | --- |
| Base URL | `https://chat.rcrumana.xyz/api` |
| Model ID | `DeepSeek-V4.1-Flash-1214` |
| Authentication | Bearer token from the user's Open WebUI account |

Clients append `/models` or `/chat/completions` to that base URL. Store the key in
the client's credential store or an environment variable. Creating a replacement
key invalidates the prior key for that account.

The [API access hook](../cluster/apps/ai/openwebui/api-access-job.yaml) reconciles
the global API-key toggle, the default user API-key permission, and the two allowed
API path prefixes after Open WebUI syncs. It copies the 1017 workspace model
registration and its grants to 1214 when the new registration is missing.
Open WebUI checks these grants when listing models and serving chat requests.

### Delegate from Codex to DeepSeek

Run the following from a current cluster checkout on the laptop. Use Python 3.11+
with venv and pip, and a Codex CLI installation on PATH. Tested with CLI 0.174.0
on Linux and macOS. The installer registers a local stdio MCP server, installs
the pinned SDKs into a user virtual environment and installs or upgrades the
stock homelab profile. It preserves project trust settings and leaves customized
profiles alone. On first setup of the DeepSeek model catalog it downloads and
checksums the Codex 0.174.0 base instructions. Run the same command after
pulling updates and start a fresh Codex session to reload the profile.

```bash
python3 scripts/remote-access/deepseek-task/install.py
```

On a new machine, start `codex -p homelab` and complete the Authentik browser
sign-in. Workers reuse that gateway credential. Open a fresh **plain `codex`**
session in the checkout you want the workers to inspect. The parent uses its
normal provider. Check `/mcp` for `homelab-deepseek` and try:

> Use deepseek_task to trace a Codex request from ingress to TensorFold. Ask the
> worker to cite files, wait for its answer, and spot-check one citation.

Each worker has its own ephemeral Codex thread. By default it starts read-only
in the checkout where the MCP server launched. For edits in a separate Git
worktree, create the worktree first and select it when starting the worker.

```json
{
  "action": "start",
  "task": "Implement the parser change and run its tests.",
  "sandbox": "workspace-write",
  "working_directory": "/home/dev/worktrees/parser"
}
```

The selected directory replaces the original checkout as the worker's project.
Changing directories in a shell command cannot expand the sandbox. If a task
also needs to write elsewhere, include `"additional_writable_roots": ["/home/dev/build/parser"]`
on the same `workspace-write` start. Supply only directories the parent is
authorized to grant. Both fields take existing absolute directory paths.
The bridge resolves symlinks and rejects broad roots such as the filesystem
root and the user's home directory.

Follow-ups keep the same paths. Start a new task to change them. A `message`
can switch the sandbox mode between turns. Read-only mode blocks edits in all
selected directories. Assign parallel writers separate worktrees or distinct
files and review their diffs. External MCP servers, plugins, hooks and recursive
delegation are disabled for workers.

| Action | Arguments | Behavior |
| --- | --- | --- |
| `start` | `task`, optional `acceptance`, `sandbox`, `working_directory`, `additional_writable_roots` | Return a new task ID immediately |
| `status` | None | List queued and active tasks with progress and the server's parallelism limit |
| `wait` | `task_id`, optional `wait_seconds` | Return one task's state, progress and any final answer or error |
| `wait` | `task_ids`, optional `wait_seconds` | Return all requested snapshots in order when any task finishes or the shared timeout expires |
| `message` | `task_id`, `task`, optional `sandbox` | Add instructions to queued work, steer a live turn, or continue the same thread after completion |
| `cancel` | `task_id` | Cancel queued work or interrupt an active turn |

Use `wait_seconds=0` to poll. The default is 20 seconds and the maximum is 30.
For a batch, pass a nonempty list of distinct IDs. A task that has already ended
causes an immediate return. Read each result in `tasks`, then use `pending_ids`
as the next call's `task_ids` until the list is empty. A timeout or cancelled
wait leaves the workers running.

Each snapshot includes `progress`. Elapsed time includes time in the queue.
`last_event_seconds_ago` is null until the first worker event. A quiet interval
can mean a long command or model request. Check `activity`, `last_tool`,
`tool_calls` (including calls in progress) and `active_tools` together.
Timers freeze when a turn ends. Continuing the thread starts fresh counters.
Steering a running turn keeps its counters.

During a wait, MCP clients that request progress receive a brief update at the
start and about every five seconds. The progress value measures seconds spent
waiting. Activity labels such as `searching files` come from event types.
Progress excludes prompts, paths, command text, tool output and model text.
Final answers and errors still go to the caller through the usual task result.

When Codex reports usage, `progress.last_usage` shows the most recently
reported request's input, cached input, output, reasoning and effective context
window. Reasoning is included in output. `remaining_at_default` compares that
output to the default Responses limit. This estimate can lag an active stream
and cannot account for explicit overrides. Every tool continuation starts a new
generation. If a worker fails with `error_code=max_output_tokens`, inspect its
partial edits and tool effects before retrying a smaller unit of work.

Four turns can run concurrently per MCP server process. Additional starts and
follow-ups queue in order. An idle thread retains its context and frees its slot.
Task IDs last for the lifetime of the MCP server. To change the limit, rerun the
installer with `--max-parallel N` and open a new session. Updates retain that
setting. To unregister the tool, run `codex mcp remove homelab-deepseek`.

## Capacity and budgets

TensorFold uses pinned ARM64 images, host networking, the NVIDIA runtime and both
CX7 interfaces. The direct cable connects port 1 on Spark 1 to port 0 on
Spark 2. Each rank selects its local RDMA devices in `ranks.yaml`. The two
jumbo-frame networks are `192.168.100.0/24` and `192.168.101.0/24`, with
`.10` on Spark 1 and `.11` on Spark 2. Model files are read-only mounts from
`/var/lib/ai/models/deepseek41-1214` on each Spark. The supervisor verifies preparation
receipts and rank weights, requires 112 GiB available before loading, and stops
inference on sustained low host memory.

| Limit | Current setting |
| --- | --- |
| Per-request context, including generated tokens | 1,048,576 tokens |
| Shared token pool across both ranks | 2,621,440 tokens |
| Engine lanes | 4 |
| Codex homelab profile per worker | 600,000 configured, 570,000 usable, compaction at 400,000 tokens |
| Simultaneous HTTP POST requests across all gateways | 4 active, up to 4 waiting for a slot |
| Runtime host memory guard on each rank | Two consecutive readings below 1 GiB available |
| Per-POST allocator on rank 0 | 320 MiB, up to 1,280 MiB across all four slots |
| Codex and other Responses requests, default total | 65,536 tokens including up to 32,768 allocated to thinking |
| Chat Completions, default total | 131,072 tokens including up to 32,768 allocated to thinking |
| Explicit total output ceiling for both routes | 131,072 tokens |
| Gateway inference timeout | 3,600 seconds |

A large output reservation reduces prompt capacity available to concurrent calls.
The [gateway budget policy](../cluster/apps/ai/llm-gateway/budget_rules.py)
applies to individual generations, including each continuation after a tool call.
Reasoning, tool arguments and the answer share the output limit. The gateway
honors smaller explicit budgets and disables thinking for requests below 32
tokens. The thinking allocation defaults to half the total up to 32,768.

Codex uses native `/v1/responses`. The LiteLLM pre-call hook sets
`max_output_tokens` and passes TensorFold's `thinking_budget` through
`extra_body`. Chat Completions uses `max_tokens` or `max_completion_tokens`
and a top-level `thinking_budget`. Direct TensorFold calls also default to
65,536 generated tokens and a 32,768-token thinking budget. Keep both routes covered
when upgrading LiteLLM. Verify the outgoing fields with a synthetic backend
and compare an omitted limit, an explicit 65,536 and a small limit. Check final
usage and termination on a streamed response. Keep request and response content
out of diagnostics.

For a rendered prompt of P tokens with room for an answer, the largest
acceptable explicit output budget is `min(131072, 1048576 - P)`. At the
maximum output, P can be at most 917,504. At the Responses default it can
be 983,040. A client's own context limit can be smaller. Count tokens after
rendering, including system text and tool schemas.

The homelab profile uses its own model catalog so Codex can use 95% of
600,000 tokens without the fallback model's smaller context limit. Codex checks
the 400,000-token compaction threshold between generations. A single response
or tool result can cross it. At the threshold, 170,000 tokens remain in the
usable window, enough for the largest permitted generation plus 38,928 tokens.

Each active sequence needs `ceil((P + output_budget + 18) / 2048) * 2048`
positions within one 1,310,720-position shard. Two equal sequences per
shard have room for 655,342 prompt-plus-output tokens each. Four such
sequences can each reserve 131,072 output tokens with 524,270 prompt
tokens. Larger combinations can queue in the engine. Slots and pool capacity
are separate limits.

TensorFold preallocates the shared KV cache when the ranks load. Longer
contexts use more of that pool. Changing the Codex profile does not increase
the allocation. The Sparks share memory between CPU and GPU. Prompt processing,
output buffers, prefix caching, CUDA graphs and other processes can still
change available memory during inference.

The [native server patch](../scripts/ai/deepseek41/patches/1214-engine.patch)
keeps one growing buffer per output item and reuses memory for streamed
JSON frames. Rank 0 admits POSTs by slot count alone. Each admitted POST
gets a 320 MiB allocator whose pages are committed on demand. Concurrent
prompt preparation has no separate memory floor
(`TENSORFOLD_PREPARE_FLOOR_GIB=0`). Up to four additional callers
can wait about eight seconds for a slot.
If the wait expires or the queue fills, back off and retry the HTTP 503.
Health and metrics remain available. The reservation ends on
completion, failure or disconnect. Stored Responses have a separate 64 MiB
retention limit. The prompt cache is 256 MiB. Codex sets `store=false`.

Each supervisor samples Linux `MemAvailable` every 250 ms. With
`MEMGUARD_GIB=1`, two consecutive samples below 1 GiB stop the rank.
Concurrent requests can still exhaust host memory and interrupt the whole
pair. The 112 GiB startup check applies only before loading the model.
For live qualification monitor both ranks and stop the probe well before
the supervisor's 1 GiB guard. Exit 75 can indicate low memory or a broken
rank pair. Inspect logs and use the [paired recovery procedure](#change-and-operate).

### Qualification on 2026-12-16

With serving revision `59860df7`, the live Responses route echoed 65,536
when Codex omitted the budget and rejected 131,073 with HTTP 400. A synthetic
request to LiteLLM with 122 input tokens and thinking disabled generated
exactly 131,072 tokens in 1,209 seconds. The probe alone set `ignore_eos`
to exercise the limit. It received a terminal `response.incomplete` event
with reason `max_output_tokens`. Neither rank restarted. The supervisors
reported minima of 3.20 GiB and 4.01 GiB available.

Four read-only Codex workers finished together in 18.3 seconds. In a separate
burst, a fifth short native request waited 2.61 seconds for headers and all
five returned HTTP 200. Concurrent full-length outputs were tested with the
scripted server only. Repeat the measurements after changing the engine,
gateway, model, memory allocations or other workloads on the Sparks.

With the updated homelab profile, a live worker reported a 570,000-token
window and completed a tool call. With synthetic Responses usage counters,
Codex 0.174.0 continued at 399,999 tokens and compacted at 400,000.

## Identity and persistence

Authentik supplies Open WebUI OIDC login. Allowed and administrator groups are
configured in [Open WebUI settings](../cluster/apps/ai/openwebui/config.env);
access and enrollment are described in [Security and access](security-access.md).
Local signup and the password login form are disabled. External Secrets projects
Vault credentials; values belong outside Git and command output.

Open WebUI authenticates to LiteLLM, which holds the backend serving credential.
Do not expose either internal API as an unauthenticated ingress. Gateway policy
and [mesh access controls](../cluster/apps/ai/llm-gateway/linkerd-policy.yaml)
complement the application credentials; a healthy proxy does not prove that the
model ranks are ready.

| State | Storage and handling |
| --- | --- |
| Users, chats, OAuth mappings and saved settings | Separate `openwebui` database in the shared `pg-ai` cluster |
| Replica coordination and websocket state | Valkey Sentinel |
| Application files and attachments | Shared CephFS application PVC |
| Configured vector store | Qdrant; document text is currently attached directly, with embedding/retrieval bypassed |
| Model weights and preparation receipts | Host-local Spark model directories |
| Gateway requests and responses | No gateway database or response cache |

Saved PostgreSQL settings take precedence over Git defaults. Do not reset them on
restart. The bounded [migration hook](../cluster/apps/ai/openwebui/migration-job.yaml)
and [migration guard](../cluster/apps/ai/openwebui/migration-guard.py) own database
upgrades; application replicas do not independently run migrations.

## Change and operate

Persistent changes go through GitOps. The inference Application retains its
[`vllm` resource identity](../cluster/platform/gitops/argocd/apps/ai-inference-app.yaml)
while sourcing TensorFold. Inspect rank readiness and events as well as gateway
health before changing settings; one failed rank can stop the shared model.
[Serving monitoring](../cluster/apps/ai/tensorfold/monitoring.yaml) checks the
backend separately from proxy HTTP probes.

Change paired capacity settings and `PAIR_GENERATION` together. A paired recovery
also requires a fresh shared generation, even when capacity stays unchanged.
Restarting ranks separately under the old generation can strand one at the
startup barrier and the other in the engine. Advance the generation in Git and
verify both replacement ranks become ready. See
[Spark acceleration](media.md#spark-acceleration-and-builds) for GPU/media headroom.

[Model preparation tools](../scripts/ai/deepseek41/) retain pinned source and input
identities in `pins.json`. The 1214 runtime partitions its FP16 Engram
projections by rank and widens the weights exactly for FP32 multiplication.
The checkpoint uses its matching 1214 base-model Engram tables. Stage both downloads
with `download.py`, running a second copy with `DEEPSEEK_INPUT_ROLE=engram`.
Stop both serving ranks before running `prepare.py` and `transfer.py --execute`.
Mount the node's `/var/lib/ai/models/deepseek41-1214` at `/data/deepseek41-1214`
and the deployed chat template at `/operator/chat_template.jinja` for preparation. Keep generated downloads, receipts and build workspaces outside Git.
The host-local model directory is recovery input, not disposable Pod storage.

Before upgrades, run the focused tests beside TensorFold, LiteLLM and Open WebUI,
and render their Kustomizations. To repeat the
[offline capacity tests](../scripts/ai/deepseek41/test_serving_capacity.py),
set `TF_TEST_ENGINE` to the pinned TensorFold checkout with the recipe and
1214 engine patches applied as in the [Dockerfile](../scripts/ai/deepseek41/Dockerfile).
Run `python3 scripts/ai/deepseek41/test_serving_capacity.py -v` with the
checkout's Zig version on PATH. This starts a loopback server with scripted
tokens and checks both sides of the context and output limits, four concurrent
tool streams and overload recovery. It exercises HTTP memory handling without
allocating a GPU pool or contacting the live cluster.

Recover application data using [Storage and backups](storage-backups.md) and
[Recovery](recovery.md), including the database, attachment files and matching
credentials. Open WebUI's VolSync source is paused; pg-ai backup scheduling and
archiving remain held. Neither same-cluster storage nor the staged local RGW
backup component establishes an independent, tested recovery copy.

## Temporary work notes — not operational documentation

- Broader recovery qualification and independent backup automation remain open.
