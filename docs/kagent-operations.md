# Kagent operations

The owner admin UI is **https://agents.rcrumana.xyz**, protected by Authentik and
an owner-only policy. The steady agents are `assistant`, `researcher`, and
`sre-incident-commander`. Agent definition management and cluster/account writes
are unavailable through the UI. The owner verified login, chat, and a useful
paper search/read/summary on 2026-11-11.

## Research and memory

`RemoteMCPServer/public-research` points to our own Python MCP service in
`agent-research`. `search_public_web` queries our private SearXNG instance, with
DuckDuckGo, Brave and Wikipedia enabled. `read_public_url` reads public HTML,
text and JSON with pinned DNS, bounded redirects/time/size and private-network
blocking. Search providers receive public query text. There is no logged-in
browser, JavaScript automation or personal-account credential in research.
Rate limits or stale sources are reported; a citation does not by itself prove
that a source's current-version claim is up to date.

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
