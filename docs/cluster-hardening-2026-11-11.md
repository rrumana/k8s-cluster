# Cluster hardening and Radar cleanup — 2026-11-11

Workload changes were committed to Gitea `main` and reconciled through Argo.
No mutating kubectl commands or node rebuilds were used. The original dirty
checkout was preserved; implementation used an isolated worktree.

## Decisions and boundaries

The public/restricted HAProxy split works. The separate admission policy uses
Audit/Warn: it reports invalid future declarations while admitting them. No
runtime ingress bypass was demonstrated, and enforcement was not changed to
Deny. Existing AppProjects were retained.

Independent backups remain unavailable and VolSync/CNPG backup holds remain in
place. The dead-man/Watchdog receiver is pending at the owner's request. Local
PC Vault and etcd snapshots captured for this work are recovery aids, not tested
restores or remote backups.

## Original operational issues

| Finding | Resolution |
| --- | --- |
| Root Argo drift loop | Removed the GPU Application's finalizer declaration that its controller repeatedly removed. Root synchronization stabilized. |
| Two historical failed Renovate promoter Jobs | Fixed registry/catalog coverage and validation; retired recovered failed Jobs. Future promoter Jobs have a one-day TTL. The post-fix scheduled run at 19:30 UTC succeeded. |
| Historical failed Linkerd heartbeat | Retired the failed run after confirming recovery; corrected its Prometheus target to the shared monitoring service. |
| Rook RGW duplicate `POD_NAME` | Identical generated values, with no functional ambiguity. Upstream [PR 18780](https://github.com/rook/rook/pull/18780) fixes the operator; wait for a released patch rather than editing generated Deployments. |
| GLM Service without endpoints | Removed the active Service/ServiceMonitor for the parked zero-replica model. The model definitions remain available for an intentional reactivation. |
| Gitea VolSync cache PVC Pending | Changed cache access to RWO and retired the unbound invalid RWX/RBD-filesystem cache PVC. Backup pause remains enabled. |
| Obsolete OpenSearch Service | Removed its old, unmatched node-pool Service. Current OpenSearch Services remain intact. |
| OPNsense Service without endpoints | Stopped adding common labels to selectors and cleared the unintended selector. This Service uses explicit external endpoints. |
| Redis Enterprise admission Service | Retired the orphan Service for the absent operator. |
| Six Argo Services in `default` | Retired obsolete duplicates; current Services are in `argocd`. |
| Five primary PostgreSQL PDB warnings | Preserved them. Each PostgreSQL cluster has three instances, but its primary PDB intentionally selects the one primary. A zero primary disruption allowance protects writes; the operator coordinates switchovers during maintenance. See [CNPG maintenance](https://cloudnative-pg.io/docs/1.25/kubernetes_upgrade/). |

The guarded, UID/resource-version-aware cleanup removed 39 obsolete objects:
24 TLS Secrets, eight Services, three recovered failed Jobs, one unbound PVC,
and an unused legacy Gateway with its two HTTPRoutes. Its Job and temporary
permissions were removed after successful completion. Source and guard tests
remain under `cluster/platform/maintenance/2026-11-radar-cleanup`.

## Certificates, Vault and logging

All live user-facing Ingress hosts use `rcrumana.xyz`. The retired
`*.k8s.rcrumana.xyz` Certificate, unused Secrets and Gateway routes were removed.
A new apex/wildcard certificate was issued before switching HAProxy's default.
The controller's previously ignored ConfigMap setting was replaced with the
correct command-line argument. Live checks verified the fallback wildcard and
the Argo/Plex certificates against hostname and public trust roots.

Internal Kubernetes/service identities intentionally retain their `.svc` DNS
names. All cert-manager Certificates are Ready. The only remaining high TLS
expiry finding is Linkerd's healthy 48-hour issuer certificate, renewed 24 hours
before expiry; extending its lifetime merely to clear a generic audit is not
appropriate.

Vault now serves verified TLS to ESO and other network clients. Network HTTP
is closed; HTTP remains bound to pod loopback for local recovery/unseal.
Certificates reload after renewal. An isolated startup test preceded each
stage, followed by a sequential, eviction/PDB-respecting rollout of the three
existing peers. No Raft membership or PVCs were replaced. All peers are unsealed
and Ready, and the Vault ClusterSecretStore is Ready over HTTPS. Temporary
rollout permissions and the maintenance-only network exception were revoked.
Opt-in kagent credential Jobs now mount only the public CA, verify HTTPS, and
restrict advertised leader addresses to the three expected Vault SANs. They
were updated for future use, not executed.

Data Prepper and Grafana now have the OpenSearch CA and enable certificate
verification. Direct chain/hostname checks passed; Data Prepper's live TLS
configuration and current log delivery were verified. Grafana's provisioning
was reconciled, but its datasource-health API could not be verified: the
Kubernetes admin Secret returned HTTP 401 against the existing persistent
Grafana account. No account password was reset. Reconciling that credential
and replacing the shared OpenSearch administrator with separate ingestion/query
accounts remain follow-ups.

## Reservations and posture

Added measured reservations for all five PostgreSQL clusters, cert-manager,
ESO, Linkerd/Viz, Grafana, exporter/operator components, Rook daemons, VolSync,
MetalLB, metrics-server, snapshot-controller and the seven Argo workloads.
Argo now reconciles its existing installation through a dedicated Application;
its Namespace remains owned by `namespaces`. The Argo images were preserved,
pruning is disabled for self-management, and there is no cascade finalizer.

Valkey requests were reduced to 256 MiB and CSI plugin/registrar requests to
256/64 MiB using observed memory history, while retaining their existing limits.
CSI controller sidecars retain 128 MiB requests. Established 8 GiB OSD
requests/limits and GPU model reservations remain unchanged.

A scheduler-accounting snapshot after these changes showed 228.83 GiB requested
against **241.74 GiB allocatable**, including effective init/native-sidecar
requests. Per-node requests were Eva 1: 60.05, Eva 2: 55.13, Eva 3: 59.56, Eva 4:
54.09 GiB. This is scheduling headroom, not free physical RAM. Packing is tight
on Eva 1/3, and some infrastructure containers still request no memory. Blindly
applying all proposed application increases plus host/control-plane reservations
would exceed the budget. Remaining priorities include API-server memory,
LiteLLM/OpenWebUI, qBittorrent and selected application bursts; use another
capacity review and measurements before adding those reservations. Do not infer
GPU unified-memory demand from cgroup working sets alone.

Disabled unused API-token automounting on ordinary application ServiceAccounts;
existing pods inherit this on their next rollout. OpenWebUI, LiteLLM, Data Prepper
and Uptime Kuma also declare it explicitly and received scoped capability/no-new-
privilege restrictions, including OpenWebUI's copy-only init containers. UniFi
UI readiness now checks its HTTPS listener. Its embedded systemd/cgroup
requirements were preserved.

Most remaining host-network, privileged, host-path and root findings belong to
storage, networking, GPU, sandbox, CI or embedded-system workloads. PDBs and
extra replicas are not mechanically appropriate for every singleton/PVC-backed
application. CPU limits are not a universal requirement; root-filesystem and
probe changes need application-specific checks. Nextcloud's cron sidecar does
not need the web container's HTTP readiness check. The ConfigMap "secret"
finding is OpenWebUI's public `OAUTH_ALLOWED_ROLES` list.

During Rook's rollout, Radar briefly flagged stale monitor environment values.
Read-only CRI inspection of 33 running Eva containers found identical endpoint
and membership sets; differences were ordering only. No storage restart was
needed. Ceph subsequently reported HEALTH_OK, all 15 OSDs up/in, three monitors
in quorum, and all 409 PGs active+clean.

## Prepared host changes — not deployed

The `cluster-node` branch `codex/cluster-hardening-20261111`, commit `527118d`,
contains disabled-by-default preparation for API Secretbox encryption,
metadata-only audit logging, authenticated metrics serving certificates and
capacity-gated reservations. Five focused tests and a full enabled Eva 1 build
passed; default configuration retains Kubernetes 1.37.2 and enables none of
those changes. See its [rollout guide](https://git.rcrumana.xyz/rcrumana/cluster-node/src/branch/codex/cluster-hardening-20261111/docs/control-plane-hardening.md).

The current host deployment workflow is SSH-based. It was not run under the
GitOps-only instruction. A future rollout needs an agreed host reconciliation
path, fresh recovery material, staged decryption on every API server before
any encrypted writes, a scoped Secret rewrite/verification Job, and kubeadm
upgrade persistence. Scheduler/controller/etcd scrape enablement and audit-log
shipping depend on that rollout and remain pending.

## Validation

Kustomization and Helm renders covered changed resources. Cleanup guards,
create-only Vault bootstrap/HTTPS leader validation, Renovate coverage and
promoter parser/forge tests passed. Verified native rollouts and live status
include PostgreSQL, Valkey, CSI, Vault, Argo and changed application containers.
The original 21 operational issues reduced to six expected/upstream warnings:
five primary PDBs and the Rook duplicate env entry. Final live status is recorded
in the accompanying handoff; audit counts include intentional infrastructure
exceptions and are not a claim that every resource is hardened.
