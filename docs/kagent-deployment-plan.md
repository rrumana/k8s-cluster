# kagent Deployment Plan

Planning baseline: **2026-11-08**. Execution decisions updated **2026-11-10 UTC**.

**Maintenance deferred by the owner:** Ceph expansion/autoscaler work, scrub,
and trim take priority. No Kubernetes upgrade or kagent production installation
was performed in this attempt. The earlier overnight deadline is historical;
obtain the next maintenance window before performing live rollout work. See the
[preparation handoff](investigations/2026-11-10-kagent-preparation.md).
The owner authorized Kubernetes 1.37.2 and as much of this plan as qualifies during
the maintenance window, with existing services restored by **2026-11-10 07:00 PST
(15:00 UTC)**. Service interruptions are allowed during that window. Node work
waits for completion of Ceph backfill, scrub, and trim, followed by health checks.
Application desired state remains GitOps-managed; SSH-based node maintenance is
authorized separately. Resource estimates remain subject to measurement.

Owner decisions for this rollout:

- Keep community Linkerd; the installed edge-26.11.1 image digests passed the
  recorded isolated Kubernetes 1.37.2 mesh qualification.
- Qualify kagent **1.0.0 final**, now published, with the **Substrate 1.0.0**
  version that its Go module pins; retain the 1.x native-harness architecture.
- Expose the owner-only admin UI publicly at **agents.rcrumana.xyz**, behind
  validating Authentik SSO and the public ingress contract. Public UI exposure
  does not authorize exposing Substrate or unprotected controller endpoints.
- Target Gmail and Google Calendar for **ryan.rumana@gmail.com**, Nextcloud,
  and read-only cluster services. Start with reads/draft preparation and require
  exact-action approval for consequential writes. Google Drive, reservation
  services, and generalized computer use are deferred.
- Use the web UI only initially. A possible personal Slack integration is later
  work and does not authorize connecting the owner's workplace workspace.
- Keep conversations and saved research until the owner deletes them. Disable
  kagent's default seven-day idle conversation deletion with `config.sessions.idleTtl: 0s`. Automatic
  long-term memory has the separately proposed 30-day lifetime. Prompt/response
  and private attachment telemetry remains disabled.
- There is no permanent independent backup destination yet. Existing backup
  schedules intentionally remain paused. Temporary small etcd/Vault/configuration
  recovery copies and necessary targeted database exports may use this PC, and
  copies created for this window must be deleted after verified completion.
  Do not copy bulk Ceph media/content or delete pre-existing recovery material.
  Durable cluster data has no independent continuous recovery coverage until
  the owner's remote backup server is available.
- Progress through qualified phases as time allows; the planned seven-day soak
  cannot be completed in this maintenance window. Existing service recovery and
  verification take priority over adding another capability near the cutoff.

Adopt **kagent 1.x with Agent Substrate**, the native kagent harness, and the
existing local GLM gateway. Build a small set of useful agents first, then add
account integrations and unattended work. Preserve the cluster's GitOps model:
agents diagnose the live cluster and propose repository changes; Argo CD applies
reviewed desired state.

**The first dependency is platform compatibility, not agent configuration.**
Current upstream installation guidance requires Kubernetes 1.37+, while the
cluster currently runs 1.36.6. Isolated Linkerd qualification passed on 1.37.2;
Gateway API reconciliation and the remaining runtime/upgrade gates still apply.
See the [qualification evidence](investigations/2026-11-09-kagent/qualification.json).

## 1. Decisions and qualification gates

| Decision | Planned direction | Evidence needed before production |
| --- | --- | --- |
| Runtime generation | Target 1.x; avoid an interim 0.10.x installation on the live cluster | Release-specific CRDs, charts, dependencies, and upgrade/recovery rehearsal |
| Implementation candidate | kagent `1.0.0` final and its pinned Substrate `1.0.0`; earlier research used RC3 | Rendered immutable artifacts, recorded compatibility matrix, and runtime/TLS qualification |
| Kubernetes | Separate 1.37+ evaluation environment first | Required certificate APIs; approved Kubernetes/Linkerd/Cilium/CSI/GPU compatibility |
| Harness | Native `kagent` harness for local GLM and the initial fleet | Tool calls, approvals, memory, streaming, and cancellation against the actual GLM endpoint |
| Database | Dedicated `kagent` database on existing `pg-ai` if qualification passes | TLS trust from both kagent and Substrate, connection budget, schema isolation, pgvector availability, and restore |
| Runtime storage | Dedicated Ceph RGW bucket for Substrate snapshots | Cross-worker resume, retention, credentials, and recovery tests |
| Identity | Authentik OIDC through a validating proxy, with controller authentication configured separately | Forged, expired, missing, and bypassed credentials rejected |
| Cluster authority | Read-only diagnostic tools; repository proposals for changes | Mutation denied even through shell, MCP, API aliases, and controller management endpoints |
| External accounts | OAuth credentials held by dedicated integration services | Refresh, revocation, permission separation, and approval enforcement |

Upstream now publishes 1.0.0 final alongside the 0.10.x maintenance line. These
are different deployment generations; do not combine a 0.x chart with 1.x examples.
Installing the new CRDs over an old installation is not an in-place migration.
References: [releases](https://github.com/kagent-dev/kagent/releases),
[installation](https://kagent.dev/docs/kagent/1.x/setup/installation/), and
[migration from 0.x](https://kagent.dev/docs/kagent/1.x/operations/upgrade-from-0x/).

## 2. Existing infrastructure and observed constraints

Read-only inspection on the planning date established:

| Component | Current state | Consequence for this project |
| --- | --- | --- |
| Nodes | Four x86-64 Evas; two ARM64 Sparks; Kubernetes 1.36.6 | Run agent infrastructure on Evas; reserve Sparks for inference |
| Certificate APIs | API discovery lists CertificateSigningRequest, but neither PodCertificateRequest nor ClusterTrustBundle | The documented 1.x installation prerequisites are unmet |
| Model gateway | Two LiteLLM replicas; only alias `GLM-5.3-Flash` | Reuse the gateway; embedding and vision services need separate qualification |
| Model access | Linkerd permits the OpenWebUI and gateway service accounts | Admit the actual Substrate egress caller, not an assumed agent-pod identity |
| SQL | `pg-ai` has three ready instances, PostgreSQL 18.6, and a 200-connection ceiling | Allocate a new database and bounded pools; retain OpenWebUI's capacity |
| Database TLS | OpenWebUI verifies the CNPG certificate using an explicitly mounted CA | Substrate must demonstrate equivalent server verification |
| Object storage | CephObjectStore `backups` is Ready; household bucket claim is Bound | RGW exists, but provision a separate operational snapshot bucket and credentials |
| Backups | All five CNPG ScheduledBackups remain suspended | A working S3 endpoint does not mean database backup/restore is configured |
| Other data services | Qdrant and Valkey are available | Reuse only for integrations that need them; neither replaces native kagent storage automatically |
| GitOps | Authoritative source is Gitea; Argo reconciles `main` automatically | Agent credentials must not push or merge directly to `main` |

Relevant local contracts:
[placement](workload-placement-plan.md),
[Kubernetes compatibility hold](../cluster/bootstrap/kubeadm-patches/README.md),
[maintenance baseline](updates/2026Q4.md),
[gateway configuration](../cluster/apps/ai/llm-gateway/config.yaml),
[gateway mesh authorization](../cluster/apps/ai/llm-gateway/linkerd-policy.yaml),
[AI database](../cluster/platform/base/data/data-definitions/postgres/pg-ai/cluster.yaml),
[verified database TLS pattern](../cluster/apps/ai/openwebui/externalsecrets.yaml),
[household RGW contract](household-rgw-backups.md), and
[paused AI backups](../cluster/platform/base/data/data-definitions/postgres/pg-ai/backup.yaml).

The node OS, kernel, containerd prerequisites, and kubeadm lifecycle belong to
the separate [cluster-node repository](https://git.rcrumana.xyz/rcrumana/cluster-node).
The owner authorized a staged SSH/kubeadm upgrade; it remains deferred with the
maintenance window and must preserve the control-plane/kubelet version-skew rule.

## 3. Target architecture

```mermaid
flowchart TD
    owner[Owner on the public internet] --> ingress[Public HAProxy ingress]
    ingress --> login[OIDC validating proxy]
    authentik[Authentik] --> login
    login --> ui[kagent UI / restricted API frontend]
    bridge[Remote messaging and event bridge] --> auth[Verified workload identity]
    auth --> controller[kagent controllers]
    ui --> controller
    git[Gitea reviewed desired state] --> argo[Argo CD]
    argo --> definitions[Agent / AgentTemplate / Harness / ModelConfig / MCP definitions]
    definitions --> controller
    controller --> pg[CNPG: kagent database]
    controller --> substrate[Agent Substrate API and router]
    substrate --> workers[Eva WorkerPools: sandboxed Actors]
    substrate --> snapshots[Dedicated RGW snapshot bucket]
    workers --> egress[Substrate egress gateway]
    egress --> llm[Existing LiteLLM]
    llm --> glm[GLM on Spark pair]
    egress --> tools[Scoped MCP integration services]
    tools --> reads[Read-only Kubernetes / metrics / logs]
    tools --> accounts[Email / calendar / documents]
    tools --> browser[Isolated browser and search]
    tools --> proposals[Gitea proposal branches]
```

In the 1.x design, `AgentTemplate` supplies behavior and tools, `Harness` supplies
execution configuration, and `Agent` pairs them. Conversations are Sessions held
in PostgreSQL; Substrate supplies their running Actors. Actors share pre-started
Workers, so an agent is not necessarily a Kubernetes Deployment of its own.
References: [kagent architecture](https://kagent.dev/docs/kagent/1.x/about/architecture/kagent/)
and [Substrate architecture](https://kagent.dev/docs/kagent/1.x/about/architecture/agent-substrate/).

Separate namespaces by responsibility:

| Proposed namespace | Responsibility |
| --- | --- |
| `kagent` | Controller, UI, owner-facing agents, and initial trusted WorkerPools |
| `ate-system` | Substrate control plane, router, egress, and node-agent release |
| `podcertificate-controller-system` | Substrate signing infrastructure |
| `agent-tools` | Credential-bearing integration services, task admission, and remote bridge |
| `agent-research` | Browser/research services and, if needed, a separate WorkerPool |

These are proposed namespaces, not existing resources. Start with one owner;
namespace separation must not be presented as complete application tenancy.
Use separate services and credentials for personal, research, and platform tools.

## 4. Runtime and node qualification

Create an isolated Kubernetes 1.37+ evaluation environment with no production
kubeconfig, node password, Vault root credential, or personal account tokens.
Use a host/VM capable of exercising the sandbox runtime; a convenient container
cluster is useful only if it supports the required node operations. Begin with
synthetic tools and a test model endpoint, then qualify access to GLM through a
deliberately scoped route. Do not expose the production gateway just for a test.

The production readiness checklist is:

- Confirm the chosen release's Kubernetes version and certificate API versions.
  Recheck against its tagged source; online 1.x documentation can advance.
- Resolve the existing Linkerd compatibility hold through the normal cluster
  maintenance process. Review Cilium, CSI, CNPG, NVIDIA components, and kubeadm
  version skew before any separate node-upgrade proposal.
- Prefer Substrate's `gvisor` class initially. Inspect the exact chart output
  for node-agent privileges, host mounts, devices, networking, writable cache
  paths, and Pod Security requirements on the Eva NixOS/containerd configuration.
- Record every required node change in `cluster-node`. Sandbox asset preparation
  must survive reboot and node replacement. Do not install a second ad hoc host
  container runtime based on an unrelated gVisor tutorial.
- Treat `microvm` as a later option requiring explicit virtualization/device and
  snapshot qualification, rather than a prerequisite for the first fleet.
- Test the default sandbox networking with Cilium. Qualify Linkerd on individual
  control-plane and egress components; do not inject sidecars wholesale into
  Substrate node agents or Workers before that path is understood.

Mirror sandbox runtime assets as well as images. A pinned image inventory alone
misses the assets referenced by `SandboxConfig`. Preserve checksum verification
and retain sandbox versions needed to restore existing snapshots.
Reference: [sandboxing](https://kagent.dev/docs/kagent/1.x/about/substrate-runtime/sandboxing/).

If the live cluster cannot yet meet these gates, continue evaluation separately.
Do not install 0.10.x into production solely to bypass them; that creates a second
deployment and migration project without delivering the selected 1.x architecture.

## 5. Database, snapshots, and recovery

### PostgreSQL

Provision a new `kagent` database on `pg-ai`, subject to the TLS and extension
checks below. Separate kagent and Substrate schemas, owner roles, and runtime
logins. Adapt the release-pinned setup SQL into a controlled GitOps migration
Job; retain its transaction and role assumptions. Namespace-local connection
Secrets come from Vault/ESO. Do not let CNPG managed roles and a setup Job
continually overwrite each other's role definitions.

Prefer explicit, versioned migrations before controller upgrades. Remove owner
credentials from steady-state components where the release supports that mode;
otherwise record exactly why a component retains them. Bound the combined pools
for both systems and all controller replicas. Initial target: at most 50 aggregate
connections for kagent/Substrate, with smaller per-process pools and headroom for
OpenWebUI, maintenance, and failover. Measure before raising it.
Reference: [database and operating configuration](https://kagent.dev/docs/kagent/1.x/operations/operational-considerations/).

**Database TLS is an unresolved gate.** Current installation guidance describes
a private-CA mounting limitation for Substrate. Prove verified connections from
both systems to CNPG in evaluation. Resolve through supported trust configuration
in the selected release, a reviewed packaging change, or a separately designed
database endpoint with a verifiable certificate. Do not disable verification or
replace the shared `pg-ai` certificate without a migration plan for its clients.
If isolation or extension support demands it, use a dedicated CNPG cluster after
measuring its additional memory/storage cost.

### Memory

Session transcripts, long-term memory, and execution snapshots serve different
purposes. Built-in memory uses PostgreSQL/pgvector and a separate embedding
ModelConfig. Qdrant can support a future document-search tool, but is not a
drop-in backend for this memory service. Qualify pgvector availability in the
selected CNPG image before changing `pg-ai`; do not assume it is installed.

Add an independently qualified local embedding endpoint, preferably on Eva CPU
capacity initially. The gateway currently exposes only GLM chat. Do not route
embedding requests to GLM or silently enable a hosted fallback. Start with an
explicit 30-day memory lifetime, record its embedding model/version, and test
retrieval across new conversations, user boundaries, and expiry. Changing the
embedding model requires a migration/re-embedding decision.
Reference: [agent memory](https://kagent.dev/docs/kagent/1.x/agents/agent-memory/).

### Object storage and independent recovery

Create a dedicated bucket, proposed name `kagent-snapshots`, in the existing RGW
store after reviewing its capacity and lifecycle. Use separate credentials and
policy from the household `backups` bucket and workstation identity. Disable the
bundled RustFS store for production. Configure the same external bucket/backend
on the snapshot clients and Harness locations, using the selected chart's actual
credential injection mechanism. Initial quota: 100 GiB, to be revised after
observing snapshot sizes. Do not apply blind object expiry to live snapshots.
Reference: [external snapshot storage](https://kagent.dev/docs/kagent/1.x/operations/tune-agent-substrate/).

Treat snapshots as sensitive runtime state: they can contain private documents,
session material, or transient credentials. Restrict access, avoid public object
URLs, and retain the keys needed to recover encrypted data.

Before accepting durable personal work, establish and restore-test backups of:

- The kagent/Substrate database, including schedules and runtime ownership state.
- Required snapshots and artifacts, with a recovery point compatible with the DB.
- OAuth refresh-token state, integration databases, signing pools, and stable
  encryption/signing keys through their appropriate encrypted backup paths.
- Versioned manifests, charts, images, sandbox assets, and restore instructions.

Planning targets remain a 24-hour recovery point and four-hour restore, neither
of which is currently established. The owner explicitly deferred permanent
independent copies until a remote backup server is available. For this window,
use temporary targeted recovery copies on the PC only where needed and remove
those new copies after verified completion; preserve pre-existing recovery
material. Record this recovery limitation in the operational acceptance result.
The existing RGW endpoint is useful storage, but storing all recovery copies in
the same Ceph cluster does not address complete cluster loss. Do not unpause
unrelated backup schedules as a side effect of installing kagent.

## 6. Identity, controller authority, and secrets

Use the public hostname `agents.rcrumana.xyz`, explicitly authorized by the owner,
following the existing HAProxy public-exposure/TLS contract. Put the UI behind
Authentik OIDC through a token-validating oauth2-proxy or equivalent. Begin with
an owner-only application assignment. Keep controller/Substrate management
backends internal and enforce authentication on every public API/stream route.
The web UI is the initial remote interface; messaging bridges are deferred.

**Browser SSO is not controller authorization.** Current kagent identity guidance
states that `trusted-proxy` mode relies on upstream token validation, and that
user calls are broadly authorized. Configure a validating boundary and prevent
direct controller access; a trusted-proxy setting by itself is insufficient.
Normalize identity headers, reject arbitrary user overrides, and test every
enabled transport. Workload callers need the supported verified service-account
path or an equally explicit validating boundary, not a copied browser token.
Reference: [identity and authorization](https://kagent.dev/docs/kagent/1.x/about/substrate-runtime/identity/).

The UI/API can also author Kubernetes-backed agent definitions. Preserve GitOps
by denying definition/capacity-management write methods on the normal UI and
remote bridge paths, while permitting conversation operations. Inventory the
REST/gRPC/A2A/MCP routes in the pinned release and implement a tested method
allowlist or a narrow session frontend. Kubernetes RBAC alone cannot constrain
actions that the controller performs on a caller's behalf. If the stock UI
cannot operate with this restriction, keep it as an owner administrative console
with configuration edits disabled by policy and use a constrained conversation
frontend for daily access; record and resolve this enforcement gap before
granting unattended callers access.

Manage these credential families separately:

| Credential family | Intended holder |
| --- | --- |
| Model access | Substrate egress credential injection / model connector |
| S3 snapshots | Substrate storage clients |
| Database migration and runtime | Separate Jobs and application components |
| Substrate CA/JWT pools | Signing infrastructure only |
| Authentik client and proxy cookie secret | Login proxy |
| Email/calendar refresh tokens | Dedicated account integration service |
| Gitea proposal credential | Repository tool service |
| Messaging token and callback signing key | Remote bridge / notification sender |

Keep stable PKI pool material in Vault with namespace projections through ESO.
Generate the exact upstream pool format using reviewed, pinned tooling offline
or a designed bootstrap workflow. Do not put generated private keys in Git or
regenerate signing pools on each Argo sync. Linkerd identity, Substrate identity,
Authentik login, and external account OAuth remain distinct trust systems.

## 7. GLM model integration and task priority

Use this model contract for the initial native-harness agent:

```yaml
# Design example only; validate against the selected release's CRD before use.
apiVersion: api.kagent.dev/v1alpha3
kind: ModelConfig
metadata:
  name: glm-flash
  namespace: kagent
spec:
  provider: OpenAI
  model: GLM-5.3-Flash
  apiKeySecret: kagent-model-access
  apiKeySecretKey: api-key
  openAI:
    baseUrl: http://llm-gateway.ai.svc.cluster.local:4000/v1
    apiFormat: chatCompletions
```

This uses the local OpenAI-compatible protocol, not an OpenAI-hosted model.
Reference: [custom endpoint integration](https://kagent.dev/docs/kagent/1.x/setup/model-providers/byo-openai/).

Substrate's egress gateway mediates Actor traffic and credentials. Determine the
actual source workload and mesh identity observed by LiteLLM, then add narrowly
scoped Linkerd and network authorization. Do not admit all of `ate-system` or
remove the gateway's existing authorization policy. The current LiteLLM setup
has shared master/backend keys and no virtual-key database; design a dedicated
agent authentication boundary before exposing a reusable model credential to
tools or Actors.
Reference: [egress and credential injection](https://kagent.dev/docs/kagent/1.x/about/substrate-runtime/networking-and-egress/).

Qualification covers streaming tool arguments, multiple tool calls, tool errors,
JSON output, reasoning effort, cancellation, compression, and model outages.
Preserve gateway forwarding of `reasoning_effort`; use only tested effort values.
Align model, proxy, ingress, and task deadlines. Start with a bounded context
budget such as 32–64k rather than filling the configured million-token maximum.

The demo's `low`, `medium`, `high`, `secure`, and `long-context` Harness names
should become reviewed local configurations. Names alone do not implement
priority, isolation, or reserved inference capacity. Keep these controls distinct:

| Control | Initial policy |
| --- | --- |
| Agent persona | Template prompt, output contract, and tool bindings |
| Harness | Native runtime, tested context/turn budgets, sandbox pool, memory, and snapshot location |
| Task admission | Bounded queues; owner interactions and incident diagnosis ahead of background research |
| Inference concurrency | Start with one background model call and at most two agent model calls total |
| Kubernetes scheduling | Ordinary application priority; no system-critical PriorityClass or preemption for an assistant |

Implement priority at a dispatcher/model-admission boundary if the selected
release does not expose the required controls. Check whether API and scheduled
invocations bypass it. Do not claim hard reservation or preemption of an already
running GLM request without a tested backend mechanism. Keep OpenWebUI latency
as a rollout metric; increasing Worker count does not increase Spark capacity.

## 8. Initial agent fleet and authority

Use the native harness first; add alternate/BYO harnesses only for a concrete
capability gap after testing their model, tool, approval, and telemetry contracts.
Harnesses are execution choices, not permission roles by themselves.
Reference: [harness configuration](https://kagent.dev/docs/kagent/1.x/agents/agent-harness/).

| Agent | Work | Proposed profile | Tools and output |
| --- | --- | --- | --- |
| `assistant` | Owner entry point, requests, briefings | Interactive | Delegate to allowed specialists; no ambient cluster/account credentials |
| `platform-orchestrator` | Route infrastructure questions | Interactive | Approved diagnostic specialists; consolidated findings |
| `sre-incident-commander` | Alert triage and mitigation proposals | Restricted, foreground | Kubernetes reads, bounded metrics/log queries; evidence and proposed next action |
| `researcher` | Open-ended investigations | Background | Search/browser; cited report and saved artifacts |
| `executive-assistant` | Inbox/calendar preparation | Personal, approval-bound writes | Separate read and write account tool bindings |
| `docs-librarian` | Cluster/repo documentation questions | Retrieval | Versioned local docs, approved external sources; citations |
| `cve-watch` | Track advisories affecting deployed artifacts | Background | Read artifact inventory and advisories; deduplicated Gitea issues |
| `k8s-cost-optimizer` | Resource-sizing suggestions | Background | VPA/Prometheus reads; proposals compatible with placement policies |
| `pr-reviewer` | Review repository proposals | Background | Read-only repository access; findings against the selected commit |

Deploy only `assistant`, `researcher`, and `sre-incident-commander` initially.
Introduce account tools afterward. Roles become capabilities through explicit
bindings, runtime identity checks, and service credentials. The orchestrator
must not freely delegate to a more privileged agent to bypass a tool restriction.

Every cluster diagnostic service must use an explicit resource allowlist:
get/list/watch of necessary Pods, workloads, Services, Events, Nodes and approved
custom-resource status, plus bounded pod logs. Exclude Secrets, arbitrary
ConfigMaps, exec/attach, port-forward, node/proxy, credential/token APIs, impersonation,
and create/update/patch/delete permissions. Redact known sensitive fields in
objects/logs before sending them to the model. Test denied subresources directly;
tool name filtering is not an authorization boundary.

Keep all cluster writes unavailable to agents, even behind a human tool approval.
For changes, use a dedicated Gitea identity and proposal branches; enforce branch
protection, no direct `main` push, no automatic merge, and no ability to weaken
required checks. Allow only intended repository paths, and prevent the proposal
identity from editing its own permissions or CI credential exposure. Argo/Helm
diagnostic tools must not expose sync, rollback, install, or uninstall actions.

## 9. Account integrations, browser access, and remote communication

Build or select maintained, permissively licensed MCP services for each missing
integration. Record their source, immutable artifact, license, OAuth behavior,
tool list, and credential storage before adoption. Treat these as additional
components to implement, not capabilities automatically supplied by kagent.

For email/calendar, register provider-specific OAuth applications with minimal
scopes. Authentik login does not confer access to Google or Microsoft data.
Persist refresh state in an encrypted integration store, with a stable encryption
key from Vault and a documented reauthorization/revocation flow. Validate refresh
after restart and after prolonged idle time. Do not put tokens in prompts,
Harness literal environment fields, source-controlled URLs, or browser profiles.

Initially permit reads and draft preparation. Split send/delete/invite/reschedule
tools into approval-required bindings. Bind approval to the concrete recipient,
payload, owner, and task; expire it and prevent replay. Both the client and the
native harness must support the HITL extension. A messaging channel that cannot
show and return that approval should link to the authenticated UI and leave the
operation pending. An unavailable approver must not become implicit consent.
Reference: [human approval contract](https://kagent.dev/docs/kagent/1.x/agents/human-in-the-loop/).

Enforce consequential writes in the integration service as well: a direct HTTP
request from an Actor must not bypass an approval-required tool binding. Keep
read and write credentials/endpoints separate, verify the caller's runtime
identity, and require a service-verifiable approval bound to the exact action
where writes are exposed. Reject agent-authored claims that an owner approved
something. Keep arbitrary shell execution disabled for agents that do not need
it, and prove that an agent cannot use another allowed endpoint to reach a
write-capable credential.

Run browser automation as a separate service with disposable sessions. Keep
Chromium/CDP control internal, allow public-web egress only for research, and
block LAN/cluster/metadata destinations including redirects and DNS rebinding.
Use a separate explicitly scoped path for approved internal sites. Do not let a
remote browser bypass an Actor's egress restrictions. Text/DOM browsing should
work with GLM; add a separate qualified local vision route if screenshot-based
tasks require it. Use scoped browser profiles only where login is necessary.

The initial remote interface is the public authenticated admin UI. A possible
personal Slack bridge is deferred. When a bridge is introduced, it should support
owner/channel allowlists, stable session mapping, bounded attachments, task
status, cancellation, reconnect, and deduplicated notifications. Prefer outbound
connections/polling initially. Authenticate callbacks and reject forged or stale
events. The bridge receives conversation permissions, not a general controller
management credential. Sending model output through a hosted chat service also
sends that content to the chat provider; keep sensitive detail in the private UI.

## 10. Scheduled and event-driven operation

Define useful work rather than an unbounded loop. Proposed starting schedules:

| Trigger | Work | Maximum behavior |
| --- | --- | --- |
| 07:30 daily, `America/Los_Angeles` | Personal briefing after account integration | One concise delivery; no outbound email or calendar changes |
| 08:00 daily | Cluster health summary from existing metrics | One report; alert only on a meaningful change |
| Alertmanager event | Incident diagnosis | Deduplicate by incident; bounded queries; mitigation proposal |
| Weekly | Research digest on explicitly selected topics | Fixed time/token budget; cited report |
| Daily | Advisory inventory comparison | One tracking issue per vulnerability/artifact combination |

Native schedules live in the application database, not Kubernetes CRDs. Keep
desired schedule definitions in Git and implement an idempotent API reconciliation
Job after the relevant Agents are Ready. Use stable external identifiers, retain
API IDs and concurrency tokens, detect duplicates, and disable retired schedules
without deleting their history. Test ownership under the automation identity.
Reference: [scheduled runs](https://kagent.dev/docs/kagent/1.x/agents/scheduled-runs/).

Use per-role deadlines and turn limits, bounded retries with backoff, and durable
delivery deduplication. When GLM is unavailable, retain/requeue eligible work and
notify once; do not spin or silently use a hosted model. Suspend idle execution
where supported. Approval-paused tasks must be visible and expire or remain
pending according to policy. Check missed runs and DST behavior explicitly.

## 11. Placement, availability, and observability

Select the Eva pool with `homelab.rcrumana.xyz/node-plane: storage`. Start the
production kagent controller and UI at two replicas on different hosts after
testing leader election and shared database behavior. Keep Substrate component
replicas at qualified release settings until their HA semantics are established.
Do not equate two UI pods with an available runtime.

Planning budgets, excluding existing inference/database/storage services:

| Component | Starting request / bound | Qualification |
| --- | --- | --- |
| kagent controller, each | 250m CPU / 512 MiB request; 2 GiB memory limit | Measure session concurrency and DB pools |
| UI/login, each combined | 100m / 256 MiB request; 1 GiB memory allowance | Measure long-running streams and attachments |
| Trusted Workers | Two workers, each initially budgeted 2 CPU / 4 GiB | Confirm actual Worker/Actor reservations before applying |
| Browser/research service | 1 CPU / 2 GiB request; 4 GiB memory limit | Bound sessions and shared-memory use |
| Substrate control and node agents | Reserve a provisional 4 CPU / 8 GiB aggregate, then replace with chart/measurement totals | Include per-Eva DaemonSet cost and snapshot cache/disk use |

These estimates are not upstream defaults or guaranteed requirements. Set Actor
resource requirements and finite namespace budgets; a reported Actor slot count
is not usable CPU/memory capacity. Eva 4 now has three OSDs reserving 24 GiB; a fourth would add another 8 GiB.
Re-measure actual use and scheduling requests after recovery rather than treating
pre-OSD headroom as assistant capacity. Database replicas retain their existing
application-replicated storage class; ordinary critical singleton PVCs use
`ceph-block-critical` where needed.

Integrate metrics with existing Prometheus/Grafana and logs with OpenSearch. Add
an OTel Collector/backend route if the current monitoring stack lacks trace
storage; do not deploy a second Prometheus/Grafana stack just because it appears
in a demo. Capture metadata and durations by default, with prompt/response,
OAuth-header, and private attachment capture disabled.

Alert on failed/late schedules, repeated model failures, exhausted task budgets,
worker readiness, snapshot failures/age, DB pool exhaustion, auth failures,
expiring identities, stale backups, and approval backlog. Keep correlation IDs
across notification, Session, model request, and tool calls. Export an independent
failure notification path that still works when the agent itself cannot reason.

## 12. GitOps packaging and dependency order

Proposed layout; all paths are future work:

```text
cluster/platform/automation/agent-substrate/
  crds/  identity/  podcert/  atelet/  control-plane/  storage/  policies/
cluster/apps/ai/kagent/
  control-plane/  models/  harnesses/  templates/  agents/  schedules/
cluster/apps/ai/agent-tools/
  cluster-read/  repository/  accounts/  browser/  bridge/  admission/
cluster/platform/base/data/data-definitions/postgres/pg-ai/
  kagent-database.yaml  kagent-role-secrets.yaml
cluster/platform/gitops/argocd/apps/
  agent-substrate-*.yaml  kagent-*.yaml  agent-tools-*.yaml
scripts/ai/kagent/
  qualification and schedule-reconciliation tooling
```

Add namespaces, a dedicated Argo project with scoped destinations/resources,
and explicit ownership for cluster-scoped CRDs/RBAC. Protect database, bucket,
and identity resources against accidental prune. Mirror charts/images in Harbor;
include transitive images, runtime harness images, migration Jobs, and sandbox
assets in update promotion. Pin skills and tool bundles; agents cannot install
unreviewed tools or rewrite their deployed Harness/policy.

Use the following dependency sequence, with readiness gates:

1. Platform compatibility and node prerequisites, handled as a separate rollout.
2. Namespace/project policy, CRDs, Vault-backed PKI material and ESO projections.
3. Database, roles, verified TLS, snapshot bucket/policy, and migration Jobs.
4. Substrate certificate controller, `substrate-atelet`, then Substrate core.
   Preserve the upstream component version-skew and feature-gate requirements.
5. WorkerPools and sandbox assets; verify actual readiness and snapshot recovery.
6. kagent controller/UI, model/egress authorization, and authenticated access.
7. Scoped MCP services, Harnesses, Templates, and Agents.
8. Schedule reconciliation, event subscriptions, and remote notifications.

Use application waves plus verified health/dependency handling; do not assume
that independent auto-syncing child Applications wait for each other merely
because their metadata has wave annotations. Initial promotion should use small
reviewed steps with evidence captured between them. Upstream imperative install
commands are reference material: implement equivalent desired state in GitOps,
without running `kagent install`, `kubectl apply`, or Helm writes on the live
cluster from an administrator workstation.

## 13. Delivery phases and acceptance criteria

| Phase | Deliverables | Exit evidence |
| --- | --- | --- |
| 0: compatibility | Pinned release matrix, isolated runtime, node/TLS feasibility, artifact inventory | Required APIs present in evaluation; sandbox boot/resume; verified CNPG-style TLS; no live changes |
| 1: foundation | GitOps manifests, schemas/roles, snapshots, PKI, authentication, model route | Controllers/Workers Ready; authenticated owner conversation; independent backup/restore rehearsal |
| 2: useful read-only fleet | Assistant, researcher, incident agent, bounded tool services | Cited research and incident report; cluster mutations and account/credential crossover denied |
| 3: persistent assistance | Embeddings/pgvector, memory, account read/draft tools, authenticated public admin UI | Cross-session memory; OAuth refresh/revoke; correct owner/session mapping; approval lifecycle |
| 4: unattended operation | Schedules, Alertmanager bridge, admission priority, notification deduplication | Seven-day soak including model downtime, restarts, and duplicate events without duplicate side effects |
| 5: expansion | Documentation, advisory, sizing and review agents; optional alternate harness | Each new capability passes the same identity, authority, recovery, and model checks |

The acceptance suite should include meaningful failures as well as successful
chat:

- A model produces a multi-step read-tool answer, recovers from one tool error,
  and streams without executing malformed arguments.
- A research task stores a cited result and cannot reach the API server, Vault,
  internal admin endpoints, metadata addresses, or another role's browser state.
- A cluster task identifies a synthetic fault from fixtures/evaluation workloads
  and prepares a valid proposal. Attempts to patch, exec, sync Argo, access
  Secrets, or alter its own configuration fail at the service/RBAC boundary.
- Missing/expired/forged credentials, direct backend access, forged identity
  headers, unauthorized delegation, and remote definition-management calls fail.
- An approved account action executes only the reviewed payload once; rejection,
  timeout, replay, and message reconnect never trigger the action.
- A new conversation retrieves intended memory while a different owner/agent
  cannot. Restore retains the data, not merely a healthy empty service.
- Worker loss, controller leader change, CNPG failover, model outage and snapshot
  restore recover or fail visibly without duplicate notifications/PRs/actions.
- Background saturation leaves interactive requests usable; record p50/p95
  latency, time to first token, task completion, and OpenWebUI impact.

Use fixtures or the isolated environment for destructive/failure tests. The live
cluster's diagnostic commands remain read-only. Validate manifests locally
against pinned CRD schemas, render mirrored charts, run policy checks, and review
the exact diff before any future GitOps promotion.

## 14. Upgrades, rollback, and emergency stop

Keep a release bill of materials covering kagent, Substrate, certificate
controller, charts, CRDs, harnesses, sandbox versions, tools, schemas, and feature
gates. Rehearse upgrades on restored evaluation data. Existing Sessions can retain
their old compiled revision, so a successful reconcile does not prove every
running conversation adopted a new restriction. Test how to retire old Sessions
and revoke old credentials when a permission changes.

Before an upgrade, pause new scheduled/event work through its supported control
path, drain or account for active tasks, and take coherent recovery copies. A Git
revert can restore manifests but cannot necessarily undo a schema migration or
external action. Preserve old sandbox assets and snapshots until their recovery
window closes. Do not downgrade CRDs blindly or prune runtime state to fix a
failed upgrade.

Prepare an owner-operated stop path independent of the LLM: disable dispatch
and schedules, revoke affected tool credentials, and deny outbound/tool access
through reviewed GitOps controls. Pausing a schedule alone does not cancel tasks
already accepted; cancellation and queued deliveries must be handled explicitly.
Keep queued external writes from resuming automatically after recovery.

The first implementation work item is **Phase 0**, particularly Kubernetes
compatibility, verified CNPG TLS, and a working Substrate sandbox. Once those
gates pass, the remaining stages build on the cluster's existing services rather
than replacing its operating model.
