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
Planning progress identifies generation and correction; legacy workflows can also
show their separate scope-review stages. Step elapsed time uses the first dispatch
timestamp when available; older operations show an unknown start rather than
treating a poll as activity.

The incremental pipeline uses the [shared planner](../cluster/apps/ai/kagent/agent-platform-roles/roles.yaml)
and dedicated [investigator, extractor, writer, editor and reviewer roles](../cluster/apps/ai/kagent/agent-platform-roles/incremental.yaml).
The runtime exposes declared MCP tools only to investigators. Planning, writing,
editing and review have no model tools; implicit filesystem, shell and delegation
tools are disabled for these platform roles. A complete JSON object ends a control
response and closes its provider stream; the service still validates its contract.
Incomplete or malformed objects are not completed automatically. Usage is unknown
when the provider has not reported it before the stream closes. Reports remain **model-generated
and unverified**. A saved passage proves what was returned; an exact quote, checked
arithmetic or model review does not independently establish a claim's truth.
Fixture mode is labeled `Test only`; unknown capability mode disables new work.

The versioned incremental flow is selected by API `incremental: true`. Its manual
UI defaults to four concurrent investigators, adjustable up to fourteen within
sixteen shared A2A permits. Existing histories and scheduled public monitors retain
their original contract. New adaptive runs use one initial clarification round
before the research clock; an owner response advances directly to planning.
Questions and answers remain part of the ordered brief. Later instructions do not
restart generic clarification. Unanswered choices remain explicit variables when
useful unit costs or conditional comparisons are possible; a planner can still
request owner input if no useful core research can proceed.
Later clarification does not pause or reset an already-started clock.

The planner defines answer requirements, quoted owner constraints and explicit
unknowns, then assigns small evidence packets with scopes, exclusions, dependencies
and stopping criteria. Incremental v6 uses deterministic contract, dependency and
budget checks with one schema-repair attempt before dispatch. It does not run the
separate model scope auditor retained by legacy workflows. Material owner questions
return to the composer. Follow-up work can mix investigators with editors, or use
existing evidence without new research.

New plans resolve misnumbered constraint references against exact quoted text in
the ordered owner instructions. A valid reference is retained; otherwise the first
matching instruction is recorded. Unmatched quotes fail validation with specific
correction feedback. This checks quote provenance, not the planner's interpretation.

Investigators run bounded renewable slices against a shared packet budget. The
model call uses the remaining 600-second slice deadline, including queueing,
prompt processing and generation; there is no separate two-minute cutoff. The
report reviewer also allows up to 600 seconds for generation within the run budget.
The retrieval gateway copies source passage bytes, URL/hash and offsets before returning
them. Checkpoints preserve claims with exact supporting quotes; later slices can
reuse earlier passages from the same packet. A timeout or ambiguous cancellation
never creates evidence or frees a permit. Snapshot manifests bind ordered finding
and checkpoint references plus gaps to an immutable ID/digest.
Blocked packets can contribute evidence while remaining explicit task gaps;
completion requires the matching operation's completed packet receipt and evidence.

An interrupted investigator releases its scheduling slot while up to two background
extractions recover saved passages not referenced by an earlier checkpoint. Recovery
is tool-free and requires confirmed termination. It permits one additional generation
per stopped slice when the packet budget is exhausted, charged to the unchanged run
budget. Generation is bounded at 600 seconds; queueing and activity retries together
are bounded at 660 seconds. The synthesis reserve stops waiting for recovery.
Recovery cannot repeat searches, renew the packet or erase its failure gap. Failed
recovery leaves a stop reason and does not fail the run. Recovered observations retain
qualifications and an interruption note; exact quotes are checked against saved text,
while claim support still requires review.

| Boundary | New adaptive limit |
| --- | --- |
| Planning | Clarify 120s; Plan 180s; 300s cumulative active Clarify/Plan, excluding owner waiting |
| Work allocation | At most six initial packets; 56 combined research/edit jobs per round |
| Renewal | At most three slices per packet; 600s dispatch limit and 16 model turns per slice |
| Packet/run model budget | 48 turns / 1M-token budget charge per packet; 256 turns / 8M per run across revisions |
| Retrieval | 8/24/48 searches per quick/standard/deep packet; 48 external tool admissions per slice |
| Overall execution | Up to two hours; three final review cycles, plus early provisional review per round |

New operation timing is fixed at terminal observation; later cleanup does
not add to planning or investigation time.

New adaptive acquisition closes at ten turns or 300 seconds: no further search
or new URLs. Cached extraction continues until fourteen turns or 480 seconds,
then only checkpointing and finishing remain. Replayed incremental-v1 histories
retain their original eight-turn slices and 24-turn packet ceiling.

Each turn first charges a conservative input-plus-output bound. New reservations
can settle against valid runtime-forwarded provider usage; missing usage stays
charged conservatively, and old reservations cannot be settled retroactively.
Provider-reported tokens and budget charge are displayed separately; provider
metadata is not independent billing verification. The run search ceiling is `clamp(budget_seconds / 12, 16, 512)`; initial allocation
uses at most three quarters, retaining room for follow-up. Reads and retries also
have bounds; reaching a search ceiling does not establish adequate coverage.
See the [workflow](../apps/agent-platform/crates/workflow/src/lib.rs) and
[gateway](../apps/agent-platform/crates/research/src/retrieval.rs) for enforced limits.

Evidence snapshots support early provisional drafts while investigation continues.
The UI separates raw checkpoint presence, reviewer-assessed requirement coverage
and typed publication-validity issues. Coverage states are answered, partial,
unanswered or blocked by owner choice; older reviews with no assessment show
unknown. Neither model assessment nor checkpoint presence is independent factual
verification or a completion percentage. Provisional drafts are unpublished. Review binds an exact draft and snapshot; finalization must
confirm remote quiescence and seal that same snapshot before publication. A sealed
snapshot alone does not approve a draft.

Passing validity review can leave core questions unanswered. Adaptive orchestration
retains that approved partial as a fallback while pursuing bounded research or edits
for actionable core gaps, rather than treating validity acceptance as coverage
completion. Its typed stopping reason is stored separately from the immutable
approved report: coverage complete, exhausted budgets, synthesis reserve, owner
block, review limit or no actionable work explain the decision without rewriting
an earlier snapshot's gaps.

The three-cycle limit counts final review cycles, not every reviewer call: early
provisional reviews can also occur in each round. Snapshot packaging currently
accepts at most 168 combined finding/checkpoint references. Excess returns an
explicit `evidence_context_limit`, retaining earlier evidence and receipts rather
than silently removing sources. Workflow payloads (1 MiB), expanded model contexts
(7 MiB serialized) and inference token budgets have separate bounds. None is a
quota of useful sources or evidence that all source material fits a model window.

For two-hour runs, new investigation stops at 100 minutes, reserving 20 minutes for
synthesis/review; shorter runs reserve half their budget. An already-approved partial
draft may serve as a fallback, with explicit gaps and confirmed cleanup; newer
checkpoints remain saved. Without approval, drafts stay inspectable and unpublished.
The hard deadline stops work, but confirming remote termination can extend cleanup
beyond it. Pausing does not stop the clock. Typed stop reasons distinguish planning
limits, invalid output, unavailable evidence and unresolved review.

Cost checkpoints can retain explicit USD rows with source-claim links, units,
geography/date, assumptions and inclusions/exclusions. The
[calculator](../apps/agent-platform/crates/research/src/quantitative.rs) uses integer
cents, keeps gross/incremental scenarios separate and leaves unknown quantities
null. It checks declared packet-row arithmetic/ownership, not whether prices are
current, comparable or complete; range endpoints are not confidence intervals.
Adaptive rows also declare package/per-unit price basis, matching quantity units
and whether an alternative is selected for totals. Whole-package quotes use
quantity one; unselected alternative quotes are retained without being added.
These are declared-unit/selection checks, not proof that natural-language component
boundaries are non-overlapping. The writer's cross-packet totals and prose are not
automatically recomputed and still require manual verification.

```mermaid
flowchart LR
    clarify["Clarify / retain unknowns"] --> plan["Plan + contract checks"]
    plan --> slices["Bounded evidence slices"]
    slices --> checkpoints["Durable passages + checkpoints"]
    slices -->|"Stopped without checkpoint"| extract["Extract saved passages"] --> checkpoints
    checkpoints --> snapshot["Immutable snapshot"] --> draft["Provisional draft + exact review"]
    draft -->|"Targeted gaps; budget remains"| plan
    draft -->|"Approved exact draft"| seal["Confirm quiescence + seal"] --> publish["Publish / inbox"]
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

Public retrieval uses the free DuckDuckGo, Google CSE and Wikipedia engines in the
[SearXNG configuration](../cluster/apps/ai/kagent/research/settings.yml).
Qualify engine changes by inspecting the top results for topic and requested
qualifiers using representative research queries; HTTP success and result counts
alone do not establish usable search. Bing is excluded for unrelated results, Mwmbl for
insufficient research coverage, and Brave for rate limiting.
Up to fourteen distinct searches are admitted through a FIFO queue; identical searches are
cached/coalesced. Up to two SearX backend requests can overlap, with sends at least
one second apart; document reads have separate capacity. Engine failures back off independently,
so one failed engine does not suspend healthy ones. Empty partial results explicitly
indicate incomplete coverage.
Bounded backoff respects `Retry-After`, while unrelated sites can still be read
independently. These free engines provide no quota or availability guarantee.
The IPv4 reader distinguishes a hostname with no address from other network errors.
That result is cached briefly across paths and HTTP/HTTPS, with guidance to use
another observed source; it does not establish permanent or IPv6 unavailability.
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
Schedule/Tick/research/inbox path with confirmed cleanup. The
[housing benchmark](../scripts/ai/agent-platform/housing-benchmark.py) prepares only
the original question unchanged, without adding prior Q&A or operator instructions.
Clarifications and later instructions use the normal application flow; the runner
observes them without supplying answers. Explicit execution follows release qualification.
Read-only capture and offline evaluation separate provenance/arithmetic from manual
scope, coverage, contradiction and factual-support review. Assisted diagnostic runs
do not qualify as an unassisted baseline; preserve original archives and label them
through sidecars.

pg-ai archiving and scheduled backups remain held. The [local-backup component](../cluster/platform/base/data/data-definitions/postgres/pg-ai/local-backup/)
is inactive; activate only with real scoped RGW credentials, successful base/WAL
backup checks and an [isolated restore drill](../cluster/platform/base/data/data-definitions/postgres/pg-ai/restore/).
Never point production clients at the drill or archive into its source prefix.
Same-cluster RGW is logical/operational recovery, not offsite protection. Retain
matching Vault/PKI material and native workspace objects; see [Recovery](recovery.md)
and [Storage and backups](storage-backups.md).

---

## Temporary work notes — not operational documentation

- The unassisted housing benchmark uses the original 2,429-byte question
  (SHA-256 `2b06e12e…32ce78`). Run `909443b4` accepted the owner's answers but
  exhausted its 180-second Plan window after six implicit filesystem-tool calls.
  Its failed record and partial output are retained. Runtime tool isolation and
  immutable operation timing are deployed. Run `082a5c2e` made no native tool calls
  in its post-answer clarification but requested another question round before
  planning. Run `5a1364b5` advanced directly from the answer to Plan, but both
  attempts misnumbered owner quote references and failed contract validation
  after 142 seconds. Exact-quote reference resolution is deployed. Run `c0b554bd`
  produced a contract-valid plan object after 64 seconds, then echoed input data;
  its correction also overgenerated and exhausted the shared Plan window. Control
  JSON boundaries are deployed. Run `5fd68366` planned in 73 seconds and launched
  four of six packets immediately. Investigators retained 36 passages but only
  three checkpoints; the first provisional review assessed zero requirements
  answered, two partial and five unanswered. A later reviewer stream failed.
  The approved partial encountered a fallback publication metadata conflict and
  subsequently published after its exact-draft binding was repaired. Run `390beb29`
  clarified in 14 seconds and planned in 67 seconds. Its first round produced thin
  evidence; review requested targeted follow-ups. Passage extraction is deployed;
  full-answer quality and sustained useful retrieval throughput remain unqualified.
- Free search engines have no availability guarantee. IPv6 remains separate work:
  Eva router advertisements are disabled and search Pods use IPv4. Qualify a stable
  restricted egress path before considering dual stack; no IP rotation is planned.
- The next Assistant increment is an owner-scoped conversational tool loop.
  Account connections need a separate OAuth broker, PKCE, incremental read scopes,
  encrypted refresh tokens and exact approval for external actions; none is connected.
- Retain versioned workflow/prompt compatibility and legacy fixtures while histories
  need replay. Define idempotency retention before purging expired memories.
- Production report object storage, independent claim/citation validation and strict
  report word-limit qualification remain incomplete. Same-cluster backups are not offsite.
