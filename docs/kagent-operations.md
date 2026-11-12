# Kagent operations

The owner admin UI is **https://agents.rcrumana.xyz**, protected by Authentik and
an owner-only policy. The steady agents are `assistant`, `researcher`, and
`sre-incident-commander`. Agent definition management and cluster/account writes
are unavailable through the UI. The owner verified login, chat, and a useful
paper search/read/summary on 2026-11-11.

## Research and memory

`RemoteMCPServer/public-research` points to our Python MCP service in
`agent-research`. Research prioritizes thoroughness and primary evidence over
speed, with a default six-calendar-month window for recent ML papers. Research continues while useful evidence remains; individual request
bounds and provider pacing remain. Start a new conversation to adopt the updated tools and instructions.

`research_context` supplies the actual clock and cutoff. `search_papers` and
`get_papers` retrieve date-filtered primary arXiv metadata/abstracts, canonical IDs,
and original/revision dates. `read_paper` returns bounded arXiv HTML excerpts with
continuation offsets, source hashes and explicit coverage. PDF parsing is not
installed; PDF-only papers must remain labeled abstract-only.

The next implementation is described in the
[deep research plan](kagent-deep-research-plan.md), including the completed
DeepSeek test, targeted reading, report verification, compaction, staged rollout,
and acceptance gates. That document is a plan, not a record of deployed features.

`trending_papers` uses Hugging Face's JSON API for community discovery, which is
not primary verification. `search_public_web` queries private SearXNG with
DuckDuckGo, Brave and Wikipedia; partial provider failures remain explicit.
`read_public_url` retains the public page reader. Structured errors distinguish
404s, rate limits, oversized content and other failures. Provider serialization,
short-lived public evidence caching and the existing private-network/DNS/redirect
protections remain. Search providers receive public query text. No logged-in
browser, JavaScript automation or personal-account credential is present.

Research progress and the evidence ledger belong in native workspace files and
snapshots. An enforced task-identity broker/report validator and isolated PDF
parser are further work. Model-driven quality and long-run context behavior need
qualification after the separate DeepSeek cutover; tool-level checks use no GPU.

New conversations use local CPU embeddings and memory scoped to the agent and
owner. Memory has a maximum **30-day** lifetime. Conversation history and reports
remain until the owner deletes them; they are not the memory table.

Kagent1.0's upstream memory implementation can search expired rows and extend
popular entries. `memory-policy-sql/policy.sql` therefore adds a tested trigger
and row policies to the dedicated `kagent.memory` table. Runtime reads cannot
see expired entries or revive them. A five-minute cleanup calls one fixed,
argument-free SECURITY DEFINER function using the runtime role; no owner
credential is projected for steady cleanup. Changes never touch session tables.
The policy is an additional migration contract to requalify on kagent upgrades.

The embedding backend has no network egress, model-hub downloads, API credential,
or public listener. An authenticated bounded sidecar serves only embeddings.
The model/revision, ONNX hashes, image digests and build inputs are under
`cluster/apps/ai/kagent/images/`. Kagent1.0's single OPENAI_API_KEY environment
slot means chat and embeddings share the dedicated inference-only key; the
shared LiteLLM master stays exclusively in the model boundary.

Sessions pin their compiled runtime configuration. After credential or tool
changes, start a new conversation to adopt the new configuration. Existing
history remains readable. The dedicated inference key was rotated after TEI's
startup logger exposed its first value during qualification; old values are
rejected, and TEI now receives no credential. Do not pass API_KEY to that backend.

## Specialist handoffs and collaboration

The assistant has `public_research` and `sre_diagnostics` subagent bindings.
Pinned kagent 1.0 uses shared subagents compiled from AgentTemplates inside the
parent's Actor/Harness. They hand off the conversation and share runtime/context;
they do not provide isolated worker sessions returning reports for coordinator
synthesis. Nesting is one level; dedicated agentRef subagents are not served.
See [the delegation example](https://www.kagent.dev/docs/kagent/1.x/examples/agent-delegation/).

A true collaborative workflow needs an orchestration layer with approved
participants, separate task/session identity, controlled context sharing, result
collection, cancellation and loop termination. A2A or a custom Harness can support
that implementation. Native shared handoffs must not be treated as a privacy
boundary when account integration is added. The assistant instructs a new public
research conversation when its current context contains private cluster/account
data.

## Desired state and access

The authoritative source is Gitea `rcrumana/k8s-cluster`, branch `main`.
Node package source is `rcrumana/cluster-node`, branch `master`, commit 48f74b0
for this upgrade. Permanent changes go through the repositories and Argo.
Temporary operational cordon/drain, diagnostic port forwards and removable test
inputs must be cleaned up. Do not use imperative apply/Helm installation for
permanent changes.

Controllers, two native workers, read tools and embeddings run on the Eva storage
plane. Atelets run on all four Evas; none run on the Sparks. The two native workers
have no per-host exclusion. Plex and ARR also use the storage-plane selector,
with ARR's noatime/rasize tuning and shared incomplete-download storage preserved.
The GPU services retain their intentional placements.

One-time PKI/database/bootstrap, migration and qualification Applications are
retired. Their source remains for reviewed future work. The kagent DB owner URI
ESO lives only in the inactive `memory-migration` source; recreate it for a
reviewed migration and retire it afterward. Substrate's upstream owner connection
remains necessary for its runtime-managed database objects.

## Monitoring and stop path

The existing Prometheus stack scrapes kagent's controller over verified internal
TLS with its own service account and a /metrics-only reader binding. The internal
metrics certificate is separate from the public UI certificate. PrometheusRule
`kagent-platform` alerts on unavailable deployments and overdue memory cleanup.
Missing/invalid credentials return no metrics; upstream currently returns 500 for
a malformed token rather than 401. A valid unprivileged service account gets 403.
Coordinate metrics CA/leaf/trust replacement if that CA is renewed or replaced.

No kagent schedules, account tools, Alertmanager-to-agent bridge, outbound personal
messages or consequential-write broker are enabled. The memory cleanup CronJob
is ordinary bounded database retention maintenance, not an LLM schedule.

To stop a specific task, use the authenticated UI cancellation control. For a
platform-wide stop, cancel known active tasks, then commit a change disabling
model and tool deployments and new dispatch. If immediate runtime termination is
necessary, set the WorkerPool replicas to zero through GitOps, understanding that
unsaved execution state may be lost. Keep PostgreSQL, snapshots, Vault and other
household services intact. Restoring a replica count is not approval to resume
queued external actions; account writes are currently unavailable entirely.

## Recovery and remaining gates

Etcd restore, native Vault snapshot integrity, cross-worker sandbox restore, and
independent PostgreSQL restores including transcripts, memory, owners, ACLs and
retention policies passed. For a full database restore, recreate the four role
pairs/memberships from the bootstrap source, restore the database with owners and
ACLs, and supply original passwords/signing pools from Vault. The isolated restore
fixture uses NOLOGIN stand-ins for those roles and never opens a network listener.
Keep database and required object snapshots compatible; Git revert alone does
not undo a schema migration or restore runtime data.

Standing backups remain paused by owner decision pending a remote destination.
Temporary PC recovery copies and their temporary encryption key are removed after
verification; the pre-existing owner recovery file is preserved. Same-cluster Ceph
replicas/snapshots are not an independent disaster-recovery copy.

Account setup is deferred at the owner's request; see [account setup](kagent-account-setup.md).
Before unattended operation, qualify authenticated foreground/background admission,
queue/cancel behavior, model downtime and duplicate events, OpenWebUI latency
impact, and the required seven-day soak. The two-request kagent model limit and
successful cancellation checks are not that broader priority qualification.
