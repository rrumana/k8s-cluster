# Agent platform

The platform combines Kagent/Substrate runtimes with a Rust API and Temporal
workflows. Owner Research and Assistant pages live inside Open WebUI; a separate
Discord community guide answers in approved channels; see [AI serving](ai.md) for inference.

```mermaid
flowchart LR
    owner["Owner / Open WebUI"] --> bridge["Verified owner bridge"]
    bridge --> api["Rust API"]
    api -->|"Transactional outbox"| temporal["Temporal / worker"]
    temporal --> research["Research activity service"]
    research --> invocation["TLS invocation gateway"]
    discord["Discord adapter"] --> invocation
    invocation --> kagent["Kagent controller / Substrate runtimes"]
    kagent --> tools["Scoped MCP tools / model gateway"]
    api & research --> state["PostgreSQL state / artifacts"]
```

The outbox commits dispatch intent with API state; Temporal persists execution.
Durable operation identities reconcile ambiguous sends; verified opening-message
deduplication permits retries with the exact original session, message and payload.
Taskless cancellation releases capacity only after confirmed session deletion.
Publication locks the run and fences newer instructions, status and pending commands.

## Research and Assistant

Open [Research](https://chat.rcrumana.xyz/agent-platform?pane=research) to submit a
public brief, select a run, follow events, add corrections, pause/resume, cancel
and retrieve its report. Generated titles and a compact session menu organize runs;
phase/task progress comes from durable records, without a token or tool-output stream.
Corrections replan against ordered instructions. Saved drafts are available through
Run details and controls, labeled as unpublished. Cancellation remains unresolved
until remote termination is confirmed.
Clarification questions remain beside their answers across revisions and reloads.
Planning progress distinguishes plan generation, scope review, correction and
rechecking. Step elapsed time uses the first dispatch timestamp when available;
older operations show an unknown start rather than treating a poll as activity.

The Temporal pipeline uses distinct planner, researcher, writer, editor and reviewer
[Agents](../cluster/apps/ai/kagent/agent-platform-roles/roles.yaml). Only the
researcher has public-search/read tools. Review binds the exact draft digest and
brief, but reports are **model-generated and unverified**: source URL checks and
model review do not independently establish factual accuracy or citation support.
Fixture mode is labeled `Test only`; unknown capability mode disables new work.
Before planning, missing material owner choices appear as questions in the same
composer. Answering continues the existing run; the research clock starts after
this initial clarification. The planner must preserve supplied dimensions and
comparison scope instead of inventing estimates.

A separate tool-free plan reviewer checks owner constraints, coverage, cost
ownership and dependencies before investigators launch. Rejected plans get one
correction attempt; a second rejection stops the run. Newly discovered owner choices
return to the same composer. These later questions do not reset or pause the clock.
Structural bounds are enforced separately; model approval is not a factual guarantee.
This scope reviewer uses high reasoning with an 8192-token total ceiling and a
configured 4096-token thinking budget, separate from the report writer/reviewer.

The planner chooses research and editing work from the brief, retained findings,
current draft and review feedback. Each round permits up to 56 combined jobs;
the default concurrency ceiling is fourteen within sixteen shared A2A permits.
Each evidence packet specifies its scope, exclusions, prerequisites and stopping
criterion. Dependent jobs receive accepted prerequisite findings; failed prerequisites
leave explicit gaps. Slots are reused as jobs finish. Follow-up rounds may require
no new research.

Query allowances are 8/24/48 for quick/standard/deep packets, independent of source
count. The run ceiling is `clamp(budget_seconds / 12, 16, 512)` queries; the initial
plan can allocate up to three quarters, leaving room for review follow-up. Unused
allowance is reclaimed after a job terminates. A Rust MCP gateway authenticates the
Substrate actor, binds it to its operation and enforces the allowance in PostgreSQL.
Charged queries survive retries, reconnections and revisions. Exhaustion stops
searching while reading known sources remains available. These ceilings are
initial tunable safeguards, not recommended targets.
The first report is one coherent writer generation; later editors propose exact
changes to its body. Conflicting edits trigger one coherent revision with all
proposals retained. Up to three reviews are allowed; publication requires approval
of the exact assembled or rewritten draft.

Accepted findings and their reported sources are immutable PostgreSQL records;
Temporal carries references. New runs have no eight-source quota; legacy runs retain
their original limit. The service preserves
returned references and caveats, bounds finding text to 128 KiB and rejects evidence
that exceeds the inference transport budget explicitly, without silently dropping
sources. Serialized workflow activity requests are limited to 1 MiB; excess feedback
fails explicitly and still permits remote cleanup. Planner, writer, reviewer and
editor use high reasoning with a 131,072-token
generation ceiling; investigators use 65,536. These limits include reasoning tokens
and apply per model call, not to the whole research run.

For a two-hour run, new investigation stops at 100 minutes, leaving 20 minutes for
synthesis and review. Shorter runs reserve up to half their budget. Completed
findings are retained while unfinished investigations are stopped. Reports with
unfinished work explicitly list their gaps and are marked partial; they still need
review approval. At the hard deadline, remaining work is cancelled and the run fails
if no report was published. Unpublished drafts remain inspectable. Confirming remote
termination can extend cleanup beyond the budget. Pausing does not stop the clock.
Already-started workflows retain their original orchestration version during upgrades.

Completed findings tolerate bounded formatting differences while preserving
qualifications. Eligible invalid findings get one durable reformat attempt through
a separate Agent without research tools; it cannot add sources or facts.
Unusable investigator output becomes an explicit coverage gap; without any accepted
findings, the run fails. Invalid editor proposals fall back to the writer. Transient
transport/provider errors retain bounded backoff within the run budget.

```mermaid
flowchart LR
    clarify["Clarify missing owner choices"] --> plan["Plan remaining work"] --> audit["Check scope and ownership"]
    audit -->|"Approved"| research["Investigate missing evidence"] --> draft["Write or edit current draft"] --> review["Review exact draft"]
    audit -->|"Existing evidence is sufficient"| draft
    audit -->|"Missing owner choice"| clarify
    audit -->|"One correction attempt"| plan
    review -->|"Approved"| publish["Publish / inbox"]
    review -->|"Targeted feedback; cycles remain"| plan
```

Open [Assistant](https://chat.rcrumana.xyz/agent-platform?pane=assistant) for Inbox,
Memories and Schedules. Memories support create/list/confirm/delete; unconfirmed
entries expire after 30 days and are not implicitly retrieved into chat/research.
Search finds confirmed, unexpired memories; selecting an excerpt explicitly copies
it for reuse. The Assistant pane does not yet run a conversational agent loop.
Inbox items open their exact run/report and support read/dismiss; terminal failures
are also recorded.

Schedules require an explicitly public brief and an interval from 15 minutes to
31 days. Their bounded profile permits 1–4 concurrent jobs, 60–1800 seconds and
1–2 review cycles. Only the supplied brief is sent, without private memory/chat
or cluster context. Enable operator qualification in [configuration](../cluster/apps/ai/agent-platform/config.env).
Temporal Schedules start durable Tick workflows with duplicate/overlap fences;
Run now starts one explicit occurrence. Pause/delete stop future admission,
including late ticks; cancel an existing run through its own controls. Results go
to the internal inbox, without scheduled external messages or writes. A brief needing
owner clarification fails visibly and pauses its schedule; replace it with a clearer
brief before resuming recurring work.

## Native Kagent and tools

The owner [Kagent interface](https://agents.rcrumana.xyz) uses OIDC/OAuth2 Proxy.
Its [fleet](../cluster/apps/ai/kagent/fleet/) contains `assistant`, read-only SRE
diagnosis and `researcher-candidate`. Native handoffs share context: keep private
cluster/account history out of public research; start a separate public conversation.

The native researcher uses the dedicated [research Harness](../cluster/apps/ai/kagent/fleet/research-runtime.yaml)
and [runtime hooks](../cluster/apps/ai/kagent/images/research-runtime/) for archived
passages, a reading ledger, citation validation and separate-context critic review.
Publication binds the exact draft and ordered brief; Temporal reports have their
separate unverified contract. Public fetches reject private destinations and PDFs
use an isolated parser. Cluster MCP services expose bounded reads, without shell,
Secrets or mutations.

Public retrieval uses the free Bing, Mwmbl and Wikipedia engines in the
[SearXNG configuration](../cluster/apps/ai/kagent/research/settings.yml).
Up to fourteen distinct searches are admitted through a FIFO queue; identical searches are
cached/coalesced. Up to two SearX backend requests can overlap, with sends at least
one second apart; document reads have separate capacity. Engine failures back off independently,
so one failed engine does not suspend healthy ones. Empty partial results explicitly
indicate incomplete coverage.
Bounded backoff respects `Retry-After`, while unrelated sites can still be read
independently. These free engines provide no quota or availability guarantee.
Process-local search caches and cooldowns reset when the research MCP restarts.
Metrics distinguish complete, partial and empty results, backend latency, and
engine selection/failure/backoff events. Engine selection is not a provider wire
request count. Shutdown drains accepted MCP requests for up to 25 seconds.

Eight Substrate workers supply actor placement capacity. The live model proxy
keeps its sixteen-call ceiling and queues up to fourteen additional callers for
up to five minutes. This does not increase model or provider throughput.
During shutdown it rejects new/queued calls and drains accepted streams for up to
one hour. Separate readiness/liveness probes and native Linkerd sidecar ordering
preserve that drain window; the Pod termination grace is 3660 seconds.

Substrate runs isolated actors, routes model/MCP traffic through its egress
boundary and snapshots workspaces to Ceph RGW. Conversations retain their runtime
revision. After a provider pause, restore health and send `Continue` in the same conversation;
`research/progress.json`, the reading ledger and saved draft support continuation.
For a confirmed crashed actor, use **Recover conversation**, then `Continue`.
Recovery restores the last durable snapshot without replaying the request;
preserve the conversation and account for work after that snapshot.

## Discord community guide

In the configured guild/channel, any non-bot member can mention the bot or its
configured role. Role mention triggers invocation; role membership is not required.
[Numeric allowlists](../cluster/apps/ai/agent-platform/discord/config.env) reject
other guilds/channels, bots and webhooks. DMs default to disabled and require
explicit user and one-to-one channel allowlists when enabled.

The [community Agent](../cluster/apps/ai/kagent/agent-platform-roles/discord.yaml)
provides service URLs, enrollment guidance and fresh status through four MCP tools:
`cluster_overview`, `list_workloads`, `storage_health` and `resource_usage`.
Readiness does not establish ingress, login or playback. Discord membership does
not grant application access. The adapter has no owner-API or research credential;
the Agent has no research, account-management, shell, log, secret or mutation tools.

Persisted events deduplicate execution with one active turn per channel. Context
revisions isolate community sessions while retaining old operations for reconciliation.
Replies are recorded before sending; lost acknowledgements remain uncertain.
Inspect durable delivery state before recovery rather than retransmitting blindly.

## State and access

| State | Owner and storage |
| --- | --- |
| Runs, ordered instructions, outbox, artifacts, schedules, inbox, UI memories and Discord receipts | Rust services; `agent_platform` database in `pg-ai` |
| Workflow history and visibility | Temporal; separate `temporal` and `temporal_visibility` databases in `pg-ai` |
| Native sessions, memory and runtime metadata | Kagent/Substrate PostgreSQL state; native memory uses local BGE embeddings |
| Native workspace snapshots | Substrate object-store plugin; Ceph RGW `kagent-snapshots` bucket |

The Open WebUI [bridge](../cluster/apps/ai/agent-platform/ui/bridge.py) checks stored
OIDC provider/subject on every request. Its server-only bearer credential authenticates
the API hop; an owner header alone grants nothing. Vault/External Secrets supplies credentials.

The [invocation gateway](../cluster/apps/ai/agent-platform/invocation.yaml) uses TLS,
Kubernetes TokenReview and audience `kagent-invocation`, binding each ServiceAccount
to exact Agent roles and allowed gRPC-Web methods. Token files refresh per call.
Private controller HTTP hops depend on NetworkPolicy and trusted-proxy settings.
Temporal uses hostname-verified mTLS and a cluster-local frontend, with no public UI.
Workload identity does not replace user authorization or research validation.

## Deploy, operate and recover

[Application manifests](../cluster/apps/ai/agent-platform/), [Temporal values](../cluster/apps/ai/temporal/values.yaml)
and [Kagent configuration](../cluster/apps/ai/kagent/) are GitOps-owned. Build Rust
with [pinned Nix tooling](../apps/agent-platform/default.nix), locked Cargo dependencies
and immutable image digests. Keep Kagent overlays paired with their pinned source/tests.

[pg-ai provisioning](../cluster/platform/base/data/data-definitions/postgres/pg-ai/)
reuses the existing cluster. Separate migration and runtime roles serve each
application database; the schema Jobs use migration credentials. Vault-backed
bootstrap generates missing passwords without printing them. Keep replica pools
within role and cluster connection limits; never give runtime services migrator
credentials. API/outbox, Temporal history and report receipts form one recovery
boundary, so restoring only one database can leave inconsistent execution state.

Diagnose API readiness, Temporal workers/outbox, run events, remote tasks and Argo.
Permit expiry does not free capacity; confirmed completion or explicit rejection does.
Use the [local runner](../scripts/ai/agent-platform/dev/run.sh) for isolated mocks,
[preview smoke](../scripts/ai/agent-platform/preview-smoke.py) for owner API/research,
and [proactive smoke](../scripts/ai/agent-platform/proactive-smoke.py) for one actual
Schedule/Tick/research/inbox path with confirmed cleanup.

pg-ai archiving and scheduled backups remain held. The [local-backup component](../cluster/platform/base/data/data-definitions/postgres/pg-ai/local-backup/)
is inactive; activate only with real scoped RGW credentials, successful base/WAL
backup checks and an [isolated restore drill](../cluster/platform/base/data/data-definitions/postgres/pg-ai/restore/).
Never point production clients at the drill or archive into its source prefix.
Same-cluster RGW is logical/operational recovery, not offsite protection. Retain
matching Vault/PKI material and native workspace objects; see [Recovery](recovery.md)
and [Storage and backups](storage-backups.md).

## Temporary work notes — not operational documentation

- Qualification on 2026-11-15: a live fourteen-query burst completed without queue
  rejection; a later thirty-minute sample recorded about 450 searches, no queue
  rejections/timeouts and 1.3 seconds mean queue wait. A complete scoped research
  run used one Quick packet and one search, then published a non-partial report.
  Manual source review supported its main comparison but found two missing
  qualifications. This establishes the execution path, with research quality still
  needing broader evaluation.
- Qualify sustained search throughput and research quality across several briefs;
  the 14-query burst is a short sample, not a provider quota. Free engines have no
  availability guarantee. IPv6 remains separate work; no IP rotation is planned.
- IPv6 assessment: Eva LAN configuration disables router advertisements and search
  Pods currently have IPv4-only routing/policy. A dedicated IPv6 egress gateway is
  a narrower next step than cluster-wide dual stack; either needs explicit routes,
  public-destination validation and the existing provider pacing/backoff policy.
- Measure planner latency and scope-review quality with the construction benchmark.
  Short tasks and large plans need separate acceptance cases; a valid packet count
  or budget alone does not establish a useful decomposition.
- Next Assistant increment: reuse native Open WebUI conversations with owner-scoped
  tools for confirmed memory search, own runs/inbox and a research-brief proposal.
  Show selected context before handing it to public research. Keep current inbox,
  memory and schedule controls in the existing pane.
- Account integration: a separate owner-only OAuth broker, authorization code with
  PKCE, incremental read scopes and Vault Transit-encrypted refresh tokens. Models
  and Temporal receive connection IDs, never tokens. Refresh/disconnect use durable
  version fences; external actions require approval of the exact proposed action.
  See [OAuth security BCP](https://www.rfc-editor.org/rfc/rfc9700.html),
  [provider guidance](https://developers.google.com/identity/protocols/oauth2/resources/best-practices)
  and [Vault Transit](https://developer.hashicorp.com/vault/docs/secrets/transit).
- Consolidate reproducible UI publishing through the repository packaging script;
  verify source/bridge hashes and retain rollback provenance. Physically purge
  expired unconfirmed memories only after defining retention for idempotency records.
- Retain versioned Temporal branches and prompt formats while histories need replay.
  The Rust inference proxy is tested but is not on the live model route; migrate
  traffic explicitly before retiring the Python proxy or related fixtures.
- Production report object storage, independent citation validation, strict report
  word limits and broader Discord acceptance checks remain future work.
