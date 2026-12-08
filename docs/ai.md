# AI serving

[Open WebUI](https://chat.rcrumana.xyz) provides authenticated chat through LiteLLM
and the paired TensorFold deployment of `DeepSeek-V4.1-Flash-1017`. Both Spark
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

In Open WebUI, select `DeepSeek-V4.1-Flash-1017`. Approved internal OpenAI-compatible
clients use `http://llm-gateway.ai.svc.cluster.local:4000/v1`, the same model ID and
their workload credential; keep its value outside Git and command output.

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
| Model ID | `DeepSeek-V4.1-Flash-1017` |
| Authentication | Bearer token from the user's Open WebUI account |

Clients append `/models` or `/chat/completions` to that base URL. Store the key in
the client's credential store or an environment variable. Creating a replacement
key invalidates the prior key for that account.

The [API access hook](../cluster/apps/ai/openwebui/api-access-job.yaml) reconciles
the global API-key toggle, the default user API-key permission, and the two allowed
API path prefixes after Open WebUI syncs. Open WebUI also checks the user's role
and model access on requests. Manage these settings in Git.

## Capacity and budgets

TensorFold uses pinned ARM64 images, host networking, the NVIDIA runtime and both
CX7 interfaces. The direct cable connects port 1 on Spark 1 to port 0 on
Spark 2. Each rank selects its local RDMA devices in `ranks.yaml`. The two
jumbo-frame networks are `192.168.100.0/24` and `192.168.101.0/24`, with
`.10` on Spark 1 and `.11` on Spark 2. Model files are read-only mounts from
`/var/lib/ai/models/deepseek41` on each Spark. The supervisor verifies preparation
receipts and rank weights, requires 112 GiB available before loading, and stops
inference on sustained low host memory.

| Limit | Current setting |
| --- | --- |
| Per-request context, including generated tokens | 1,048,576 tokens |
| Shared token pool across both ranks | 4,227,072 tokens |
| Concurrent serving streams | 16 |
| Gateway default total generated tokens | 131,072 |
| Gateway default thinking allocation | 32,768 tokens within the total |
| Gateway inference timeout | 3,600 seconds |

A large output reservation reduces prompt capacity available to concurrent calls.
The [gateway budget policy](../cluster/apps/ai/llm-gateway/budget_rules.py) honors
smaller explicit requests, bounds thinking and leaves room for an answer. Thinking
is disabled for tiny requests. Output limits apply to generated reasoning and
answer text together, rather than granting a second independent answer budget.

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

## Private DeerFlow research trial

[DeerFlow](https://deerflow.rcrumana.xyz) is a separate LAN/Headscale application.
Sign in with Authentik using the everyday owner identity or a verified-email user
assigned to `app-deerflow`. Local registration is closed. The dedicated local
bootstrap administrator is for recovery. Initialize a fresh database through
the gateway's loopback API before admitting users. The credentials live under
`kv/apps/ai/deerflow-trial` in Vault.

The [application manifests](../cluster/apps/ai/deerflow/) use the frontend,
backend, routing, and public bootstrap and deep-research skills from [DeerFlow
v2.2.0](https://github.com/bytedance/deer-flow/releases/tag/v2.2.0).
Kustomize tracks the application configuration and skills as content-hashed
ConfigMaps. When upgrading, compare the tagged Helm templates and its frontend
routing, backend command, configuration schema, skills and reader adapter together. The packaged
frontend starts the bundled Next.js executable directly.

Open **Agents → New Agent** to create a personal assistant. Give it a name,
describe its behavior, then choose **More actions → Save agent** in the setup
conversation. Open its gallery card to chat or edit its settings. Each user
has their own agent names and definitions in PostgreSQL. **Import Agent**
accepts the [research reviewer package](../cluster/apps/ai/deerflow/examples/research-reviewer.json).
It asks the local model to open material sources, hold comparison assumptions
fixed, and check the arithmetic. Importing creates a personal copy.

The research worker sends Chat Completions through a dedicated proxy that
authenticates a trial credential and forwards only that operation to LiteLLM.
SearXNG sends queries to public search providers. Crawl4AI opens source pages on
an isolated network path. Both run on Eva. The cluster's
[web fetch tool](../cluster/apps/ai/deerflow/research_reader.py) returns up to
8,192 Markdown characters and a continuation offset for longer pages. Each
request reads the live page again, so changing pages can shift offsets. A citation can
also come from a search snippet. Check the source page when a conclusion
depends on a specific figure. This trial enables thread files and
public web research. Host shell execution, a persistent interactive desktop and
personal account connectors are outside its configured toolset.

`pg-ai` hosts the separate `deerflow` database, including users, conversations,
scheduler state and LangGraph checkpoints. Thread files and runtime data use
the application PVC. Database and volume
recovery share the cluster's [backup limitations](storage-backups.md). One
gateway runs the scheduler, with at most one scheduled job executing at once.
Interactive chats also consume shared Spark capacity. A gateway restart can
interrupt an active investigation. Reopen the original thread to inspect its
saved work before continuing. A closed browser tab and a restarted gateway
have different effects.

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
identities in `pins.json`. Prepare and verify both hosts while serving is stopped;
mount `/var/lib/ai/models` at `/data` for the image's `/opt/tensorfold/tools/inputs`
utilities. Keep generated downloads, receipts and build workspaces outside Git.
The host-local model directory is recovery input, not disposable Pod storage.

Before upgrades, run the focused tests beside TensorFold, LiteLLM and Open WebUI,
and render their Kustomizations.

Recover application data using [Storage and backups](storage-backups.md) and
[Recovery](recovery.md), including the database, attachment files and matching
credentials. Open WebUI's VolSync source is paused; pg-ai backup scheduling and
archiving remain held. Neither same-cluster storage nor the staged local RGW
backup component establishes an independent, tested recovery copy.

## Temporary work notes — not operational documentation

- Broader recovery qualification and independent backup automation remain open.
