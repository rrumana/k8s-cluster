# AI services

OpenWebUI and Kagent share `DeepSeek-V4.1-Flash-1017` through the LiteLLM gateway.
The two Spark ranks serve one model together; both machines are required.
The gateway and OpenWebUI each have two replicas on separate Evas.

```mermaid
flowchart TB
  browser["Browser"] --> edge["HAProxy ingress"]
  edge -->|"chat.rcrumana.xyz"| chat["OpenWebUI"]
  edge -->|"agents.rcrumana.xyz"| owner["OAuth2 Proxy<br/>Owner access gate"]
  owner --> agents["Kagent UI and controller"]
  agents -->|"Invoke through Substrate API and router"| runtime["Agent runtimes<br/>Substrate workers"]
  runtime -->|"Model calls via atenet-egress"| boundary["kagent-model<br/>Agent credential and budget boundary"]
  chat --> gateway["LiteLLM gateway"]
  boundary --> gateway
  gateway -->|"tensorfold-deepseek41:8888"| rank0["Spark 1<br/>TensorFold rank 0: API"]
  rank0 <-->|"RoCE rank link: one shared model"| rank1["Spark 2<br/>TensorFold rank 1"]
  chat -.->|"OIDC login"| identity["Authentik"]
  owner -.->|"OIDC login and token validation"| identity
```

Solid arrows show application requests and model communication; dotted arrows
show OIDC authentication. Authentik supplies identity alongside the request path.

| Component | Configuration | Persistent state |
| --- | --- | --- |
| DeepSeek serving | [TensorFold](../cluster/apps/ai/tensorfold/) | Host-local `/var/lib/ai/models/deepseek41` on both Sparks |
| Shared model gateway | [LiteLLM](../cluster/apps/ai/llm-gateway/) | Credentials in Vault; no gateway database or response cache |
| Chat and attachments | [OpenWebUI](../cluster/apps/ai/openwebui/) | `pg-ai`, Valkey Sentinel, Qdrant, and the shared CephFS application PVC |
| Agents and workspaces | [Kagent and Substrate](../cluster/apps/ai/kagent/) | Separate `kagent` database in `pg-ai`, object storage, and workspace snapshots |
| Public research and documents | [Research tools](../cluster/apps/ai/kagent/research/) and [document parser](../cluster/apps/ai/kagent/document-parser/) | Bounded public evidence cache on Ceph; private task evidence and receipts belong in workspaces |
| Agent memory embeddings | [Embedding service](../cluster/apps/ai/kagent/embeddings/) | Pinned BGE model supplied by an immutable image; memory stored in PostgreSQL |

## Serving and request limits

The Spark ranks use pinned ARM64 images, host networking, NVIDIA runtime, and
both CX7 RoCE interfaces. Rank zero serves the authenticated API on
`192.168.1.19:8888`; clients use the `tensorfold-deepseek41` Service through the
gateway. The startup barrier checks matching settings before either rank loads.
The supervisor verifies local preparation receipts and rank-weight sizes, requires
112 GiB available before loading, and stops inference on sustained low host memory.
Host model files are mounted read-only; preserve the shared model directory.

The serving settings provide a 1,048,576-token context, a shared 4,227,072-token
pool, and up to sixteen streams. Context includes prompt and generated tokens;
reserving a large output allowance reduces simultaneous prompt capacity.
Change paired settings and `PAIR_GENERATION` together through GitOps.
A paired recovery also needs a fresh shared `PAIR_GENERATION`, even when capacity
settings are unchanged. Restarting the ranks individually with the same generation
can let a replacement pass the barrier with a peer that is about to stop, leaving
one rank waiting at the barrier while the other waits inside the engine. Recover
by advancing the shared generation in Git and verifying both new ranks become ready.
GPU memory sharing and media workload headroom are separate from that startup
coordination; see [Spark acceleration](media.md#spark-acceleration-and-builds).

The gateway supplies high effort, 131,072 total generated tokens and a
32,768-token thinking budget by default. Smaller explicit requests receive
smaller budgets; thinking must leave answer room. Kagent's standard model profile
uses 65,536 total tokens and 16,384 thinking tokens. Its extended profile allows
131,072 and 32,768 respectively. These are limits per model call.

OpenWebUI also accounts for usage across tool continuations within one reply.
Its defaults are 131,072 generated tokens, 32,768 reasoning tokens, twelve tool
rounds and 900 seconds of work. Exhausted budgets or missing usage trigger a final
synthesis with tools and thinking disabled; a failed synthesis produces a limit
notice. The time guard runs between steps and does not interrupt an in-flight
request. The pinned-source middleware overlay fails its SHA-256 check when an
upstream image change requires review. Keep its tests with the overlay.

## Identity and data

The applications keep separate databases in `pg-ai`. Agent workspaces and their
snapshots are separate from conversation and memory records:

```mermaid
flowchart TB
  chat["OpenWebUI"] -->|"Chats, users and saved settings"| postgres["pg-ai<br/>Separate openwebui and kagent databases"]
  chat --> chatdata["Chat data services<br/>Valkey Sentinel, Qdrant and CephFS"]
  agents["Kagent execution<br/>Controller and worker runtimes"] -->|"Sessions and agent memory"| postgres
  agents -->|"Memory embeddings"| embeddings["kagent-embeddings<br/>Local BGE model"]
  agents -->|"Workspace snapshots"| snapshots["Substrate<br/>Object-store plugins"]
  snapshots --> bucket["Ceph RGW<br/>kagent-snapshots bucket"]
  agents -->|"MCP via atenet-egress"| reads["Cluster tools<br/>Bounded read access"]
  reads --> api["Kubernetes API"]
  agents -->|"MCP via atenet-egress"| research["Public research tools"]
  research --> sources["SearXNG and public sources"]
  research -->|"PDF extraction"| parser["Isolated document parser"]
```

The tool and state arrows show dependencies. Cluster reads stay in the private
tool service; public research uses its own fetch policy and isolated PDF parser.
Workspace snapshots use the S3 object-store backend at
`rook-ceph-rgw-backups.rook-ceph.svc`, in the `kagent-snapshots` bucket.

Authentik provides OpenWebUI OIDC login; application and administrator groups are
configured in `openwebui/config.env`. PostgreSQL owns saved UI and OAuth settings;
Git defaults must not overwrite them on restarts. A separate bounded Alembic hook
owns schema migration. Review the migration guard before changing the UI image.
OpenWebUI attaches extracted document text directly; its Qdrant configuration does
not enable an external embedding/reranking pipeline.

Kagent's confidential OIDC client admits the owner's stable Authentik identity.
OAuth2 Proxy validates tokens; NetworkPolicy and an exact RPC allowlist protect
the backend. Keep the controller behind that boundary. Agents reach the model
through the authenticated `kagent-model` proxy. Agent memory uses the local
768-dimensional BGE service; it is independent of OpenWebUI retrieval settings.
Memory retention and its janitor are declared in `kagent/memory-policy/`. The
installed database policy is retained there as `policy.sql` for future migrations;
the expiry CronJob calls its purge function. Historical migration and
qualification Jobs are retired.

Research tools bound public fetches, cache size and provider concurrency, reject
private-network destinations, and return source coverage and structured failures.
The document parser is an isolated service for PDF extraction. Deep research
runtime code, source revisions, local patches and build hashes live in
`kagent/images/research-runtime/`; keep those with its Nix image recipes.

External Secrets projects existing Vault credentials into each namespace. Keep
credential values outside Git and command output. Database, object-store and
application-data recovery belong with their respective storage services.
The OpenWebUI VolSync source is explicitly paused; it is not a working backup.

## Research continuation

The `researcher-candidate` Agent is the public researcher and uses the dedicated
deep-research Harness. Its existing identity is retained so conversations stay
attached. The earlier `researcher` Agent and its duplicate template are retired.
The assistant hands public research to the same deep-research template and uses
the review-enabled Harness, so that handoff has the same publication safeguards.
New chats use the current runtime revision. Existing conversations retain their
pinned revision and their own durable native state and workspace snapshots.

The runtime archives returned source passages and maintains a protected reading
ledger under `research/`. The ordered owner instructions, including later
corrections, are retained in native state and mirrored at `research/brief.json`.
Both the original question and subsequent instructions reach the critic, and
review approvals are bound to that instruction history as well as the draft.
A runner plugin commits the ordered instructions before model execution. On a
new invocation it reconciles actual user events, so a correction survives even
if its canceled generation never committed model-callback state. This path is
verified against the actual actor-local SQLite service. Model-generated compaction records are excluded from that history. Publication requires citation validation and approval
of the exact draft by a critic running in a separate context. The critic can
search and read public sources and checks the entire rendered report, including
its conclusions and qualifications. Blocking findings require revision; a
matching quotation alone is insufficient. Review verdicts and their token/tool
usage are saved under `research/review-<draft-and-brief hash>.json`, including incomplete
attempts. Review has a one-hour execution allowance; an interrupted or unfinished
review keeps publication blocked and can be retried from the saved draft. A published report is
delivered from its saved artifact. Its evidence and reading appendices can be
expanded in the admin UI.
The critic uses the brief as acceptance criteria and receives its own review
instructions. Its progress logs include tool names and per-generation token counts.
A passing review hands the approved draft to citation validation and publication;
the writer revises it when new evidence identifies a material issue.
The full review retains advisory notes for audit; only blocking findings are fed
back as correction requests, so optional polish does not restart a passed review.
Cited sources are automatically included in the reading inventory. Explicitly
selecting those same sources preserves review identity; adding uncited sources
requires a new review.
Identity also uses resolved quotations, so equivalent quote references and outer
quote whitespace preserve approval while changed quoted content requires review.
The latest submitted draft is saved automatically at `research/latest-draft.json`,
including submissions rejected for invalid arguments. It can be read to repair
the call or resume review from the existing draft.

Public research also has a local finite-arithmetic tool for probabilities,
ratios and cost calculations. It evaluates a restricted numerical expression,
with no Python execution or external I/O. The writer and critic must still
check units, statistical assumptions and proposed corrections. The OpenAI
runtime adapter honors the critic's per-request output setting independently
of the writer model's default.
Compatible thinking responses retain `reasoning_content` in ADK thought parts
and replay it with assistant messages across tool calls, separately from answer
text. Writer and critic contexts compact at their token threshold while retaining
recent tool reasoning; the critic's complete opening report packet stays in
context. The critic uses a bounded tool-result journal for older history. Shared source
passages are represented once in its packet, with claim-to-passage references;
the complete report and the source context around every selected quote remain
available. A local patch to the pinned ADK allows compaction after substantial
new context growth even when the protected opening packet remains above the
target. Failed attempts retain the ADK backoff.
Provider failures during research produce an explicit pause with continuation
instructions. Incomplete streamed tool calls are discarded before execution.
After the backend is healthy, send `Continue` in the same conversation: recover
`research/progress.json` and `research/reading-ledger.json`, then complete the
remaining brief. A paused turn is not a validated report. Do not delete a failed
conversation as a recovery step; its stored history and snapshots may be usable.

The controller reconciles confirmed crashed Actors with the existing fenced
recovery workflow. It settles interrupted tasks and restores the last durable
snapshot without replaying the request. The admin UI offers **Recover
conversation** while crash recovery is pending; once ready, send `Continue`.
Work completed since the last durable snapshot may need to be reconstructed.
Network errors and slow generations alone never trigger crash recovery.

The model boundary returns structured API errors and bounds request bytes. Its
public-document cache allows concurrent investigations while retaining the
fixed memory ceiling. Exact fetched document versions and passage locations
also survive service restarts on `kagent-public-evidence`. This public cache has
a 2 GiB logical bound and is replaceable; the private workspace receipts remain
authoritative. Very old evicted references may still need reopening and a
version check. Compaction summarizes a bounded continuation journal; if the
optional summary model fails, that journal still compacts the history. The
original events, evidence and protected latest draft remain available. Native
workspace-read results retain their identifying headers and substantive tails
in the continuation journal. Progress notes should record conclusions and next
unanswered questions after evidence batches.

The admin UI mounts a bounded page of transcript activity, with earlier/later
navigation and a return to the latest activity. Tool payloads are rendered only
when expanded. This changes presentation; saved history and model context are
retained. Existing conversations keep their runtime revision, so a new runtime
is used by new conversations while shared research-tool and UI updates also
benefit existing ones.

Control-plane and UI repairs are carried as a patch against pinned upstream
source in `kagent/images/control-plane/`. Rebuild and test that patch alongside
the research-runtime overlay when upgrading Kagent.

## Maintenance and validation

Argo application definitions live in
[`cluster/platform/gitops/argocd/apps/`](../cluster/platform/gitops/argocd/apps/).
The [inference Application](../cluster/platform/gitops/argocd/apps/ai-inference-app.yaml)
retains its existing `vllm` identity for resource ownership and now sources only
TensorFold. Shared credential names are also stable contracts used by the active
gateway and agents.
Persistent changes go through this repository. Inspect deployments, events and
Argo sync status before changing serving settings; the two Spark ranks form one
service, so a failed rank can explain unavailable inference despite a healthy
gateway process. Gateway HTTP probes check the proxy; the serving monitor checks
the backend separately.

[DeepSeek build and input tools](../scripts/ai/deepseek41/) retain the pinned
recipe/model/kernel-kit identities in `pins.json`. The ARM64 build helper accepts
a separate recipe checkout at the recorded revision. Download tools require
Python with `huggingface_hub`; preparation uses `/opt/tensorfold/tools/inputs`
from the serving image. They operate on `/data/deepseek41`; mount the host's
`/var/lib/ai/models` at `/data`. Prepare and verify both hosts while serving is stopped.
Generated downloads, receipts, logs and build workspaces belong outside Git.
Third-party terms are retained beside the serving source and inside its image.

Useful offline checks, after installing `scripts/tests/requirements-ai.txt`:

```sh
python3 -m unittest discover -s scripts/tests -p test_ai_serving.py
python3 -m unittest discover -s cluster/apps/ai/tensorfold -p 'test_*.py'
python3 scripts/ai/tests/test-pair-barrier.py
python3 -m unittest discover -s cluster/apps/ai/llm-gateway -p 'test_*.py'
python3 -m unittest discover -s cluster/apps/ai/openwebui -p 'test_*.py'
python3 -m unittest discover -s scripts/ai/deepseek41 -p 'test_*.py'
kubectl kustomize cluster/apps/ai/tensorfold >/dev/null
kubectl kustomize cluster/apps/ai/openwebui >/dev/null
kubectl kustomize cluster/platform/gitops/argocd/apps >/dev/null
```

The Kagent research, document-parser, model-proxy, embedding and cluster-tools
directories also carry focused tests. For the UI's actual patched orchestrator,
run the synthetic integration check in a separate container process:

```sh
kubectl -n ai exec -i deployment/openwebui -c openwebui -- python - \
  < scripts/ai/checks/webui-budget-integration.py
```

That check uses synthetic model/tool responses and does not save chats or invoke
real tools. Its output is transient test evidence.

Kagent maintenance retains the runtime and control-plane build wrappers, current
regression tests, and cross-domain evaluation briefs. Retired installation and
qualification Jobs are available in Git history rather than active manifests.
The [sandbox asset mirror](../scripts/ai/kagent/mirror-sandbox-assets.py) remains
for restoring the pinned worker archives to the retained snapshot bucket; it
checks existing checksums before uploading. Database bootstrap SQL and the
[offline PKI generator](../scripts/ai/kagent/generate-pki.py) remain recovery
inputs; credential values belong in Vault.

## Agent platform migration

The staged Rust/Temporal implementation, database preparation, UI overlay, and
remaining production gates are documented in [Agent platform](agent-platform.md).
Existing chat and research deployments remain the active paths until qualification.
