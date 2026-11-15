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
Durable operation identities reconcile ambiguous sends without blind resubmission.
Publication locks the run and fences newer instructions, status and pending commands.

## Research and Assistant

Open [Research](https://chat.rcrumana.xyz/agent-platform?pane=research) to submit a
public brief, select a run, follow events, add corrections, pause/resume, cancel
and retrieve its report. Generated titles and a compact session menu organize runs;
phase/task progress comes from durable records, without a token or tool-output stream.
Corrections replan against ordered instructions. Saved drafts are available through
Run details and controls, labeled as unpublished. Cancellation remains unresolved
until remote termination is confirmed.

The Temporal pipeline uses distinct planner, researcher, writer, editor and reviewer
[Agents](../cluster/apps/ai/kagent/agent-platform-roles/roles.yaml). Only the
researcher has public-search/read tools. Review binds the exact draft digest and
brief, but reports are **model-generated and unverified**: source URL checks and
model review do not independently establish factual accuracy or citation support.
Fixture mode is labeled `Test only`; unknown capability mode disables new work.
The planner chooses research and editing work from the brief, retained findings,
current draft and review feedback. Each round permits up to 56 combined jobs;
the default concurrency ceiling is fourteen within sixteen shared A2A permits.
Slots are reused as jobs finish. Follow-up rounds may require no new research.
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
    plan["Plan remaining work"] --> research["Investigate missing evidence"] --> draft["Write or edit current draft"] --> review["Review exact draft"]
    plan -->|"Existing evidence is sufficient"| draft
    review -->|"Approved"| publish["Publish / inbox"]
    review -->|"Targeted feedback; cycles remain"| plan
```

Open [Assistant](https://chat.rcrumana.xyz/agent-platform?pane=assistant) for Inbox,
Memories and Schedules. Memories support create/list/confirm/delete; unconfirmed
entries expire after 30 days and are not implicitly retrieved into chat/research.
Inbox items open their exact run/report and support read/dismiss; terminal failures
are also recorded.

Schedules require an explicitly public brief and an interval from 15 minutes to
31 days. Their bounded profile permits 1–4 concurrent jobs, 60–1800 seconds and
1–2 review cycles. Only the supplied brief is sent, without private memory/chat
or cluster context. Enable operator qualification in [configuration](../cluster/apps/ai/agent-platform/config.env).
Temporal Schedules start durable Tick workflows with duplicate/overlap fences;
Run now starts one explicit occurrence. Pause/delete stop future admission,
including late ticks; cancel an existing run through its own controls. Results go
to the internal inbox, without scheduled external messages or writes.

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
Identical searches are cached/coalesced; provider failure is reported as
unavailable rather than a genuine empty result. Partial results remain usable.
Bounded backoff respects `Retry-After`, while unrelated sites can still be read
independently. These free engines provide no quota or availability guarantee.
Process-local search caches and cooldowns reset when the research MCP restarts.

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

- Real research publication and one live Schedule/Tick/inbox lifecycle work;
  model/source quality, strict whole-report word limits and prolonged recurrence need qualification.
- Community Agent status-tool invocation works; expanded Discord member/role
  delivery, shared context and negative-scope checks remain live acceptance work.
- Rust inference admission exists but is not deployed; the shared LiteLLM credential
  does not distinguish interactive/background traffic. Production RGW report storage,
  independent evidence validation and implicit memory retrieval remain unfinished.
- Retrieval still needs provider-quality and sustained-load qualification;
  local cooldowns are not persisted across MCP restarts.
- Initial capacity qualification target: 1–1.5 searches/second and 3 document
  fetches/second with bounded burst queues. This is a projection from four
  investigators to sixteen, not demonstrated provider capacity.
- IPv6 is not deployed: nodes disable RA and Cilium uses IPv4. A stable,
  allowlisted host-egress path needs separate qualification; no IP rotation is planned.
