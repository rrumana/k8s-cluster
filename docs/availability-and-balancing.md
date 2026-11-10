# Availability and balancing on four Evas

Maintenance baseline: 2026-11-06. Eva 1–3 are control-plane/storage hosts;
Eva 4 is a worker. Sparks remain dedicated to the distributed AI workload and
required node agents. Their utilization must never influence Eva balancing.

## Availability tiers

| Tier | Policy | Examples |
| --- | --- | --- |
| Consensus and failover | Preserve three voters/instances and hostname separation; one disruption at a time | etcd, Vault, CNPG, Qdrant, OpenSearch, Valkey Sentinel |
| Replicated application | Normally two instances on different hosts, PDB minimum one, graceful shutdown and readiness checks | OpenWebUI, production portfolio, both homepages, Gitea, Authentik, LLM gateway |
| Deliberate singleton | Accept a maintenance restart; never claim seamless node maintenance from a PDB | Staging portfolio, existing single-writer/RWO applications, media jobs |

Ingress remains three replicas: its small footprint supports the shared entry
path. Reducing an application from three replicas to two is not appropriate for
an actual quorum. PostgreSQL primary PDBs intentionally allow zero disruptions:
use an operator-controlled switchover, not a blanket PDB bypass. CNPG can react
to a cordoned primary host, but verify that the switchover completes before
assuming a drain can finish. A PDB only governs voluntary eviction; it does
not protect against forced deletes, node crashes, or every rollout strategy.

The first footprint change sets OpenWebUI, production portfolio, homepage and
homepage-client to two replicas, and staging portfolio to one. Staging allows
one disruption explicitly. Application data and consensus replica counts are
unchanged. This removes six application pods without removing quorum voters.

## Resource sizing

At the start of maintenance, all 21 VPAs were `Off` and only the recommender
was installed. The complete 1.8.1 stack is now deployed, with two admission
replicas and automatic certificate rotation. Both homepages, production and
staging portfolio, and Qdrant use bounded in-place request updates. Homepage
and all three Qdrant replicas passed live updates without new pod/container
identities or restarts; admission mutation also passed a server dry run.
Qdrant reservations fell from 4Gi to 1Gi per replica, retaining 8Gi hard limits.
Eva kubelets now use NoSwap for pods while retaining host zram.
Use bounded `RequestsOnly` policies, explicit application containers, and
`InPlace` for initial adopters so the updater cannot evict pods. Keep proxy
resources managed by Linkerd separately. Inspect recommendation history and
existing limits before permitting a change. HPA utilization targets and VPA
must not independently adjust the same resource without a coordinated policy.

Do not infer safe memory budgets from idle usage or immediately following a
restart. Seven-day OSD working-set peaks ranged from about 3.8 to 5.6 GiB on
this cluster. Keep their existing 8 GiB budgets during this maintenance rather
than cutting them to an arbitrary 2–4 GiB. JVM heaps, database buffers, GPU
memory, and storage caches need application-specific limits and tuning.

Before a node reboot, verify the remaining eligible hosts can accommodate the
replacement pods' requests. Actual memory, allocatable memory, requests and
limits must be shown separately. Leave headroom for the host, control plane,
Ceph recovery and workload bursts. On 2026-11-10 Eva 4 gained three OSDs,
reserving 24 GiB under the existing 8 GiB-per-OSD policy; a fourth would add
another 8 GiB. Memory failover paging now uses current observed memory rather
than requests. For each Ready Eva, compare the other Ready, schedulable Evas'
Linux `MemAvailable` with the failed host's movable Pod footprint (anonymous
RSS plus measured container-kernel memory). Disk-bound OSDs, DaemonSets, and
Node-owned static Pods do not migrate; surviving instances remain accounted
for by their hosts' available memory. Sparks are outside this pool.

`EvaMemoryFailoverCapacity` warns after five minutes of negative headroom and
names the hypothetical failed host. Missing scrape or container metadata raises
`EvaMemoryFailoverMetricsUnavailable` rather than assuming zero usage. Running
native sidecars and Pods without requests are included. Request recordings
remain diagnostic, and per-node memory-pressure warnings remain enabled.
This is an aggregate current-load estimate; startup growth, shared-memory/tmpfs
behavior, per-node packing, affinity and storage attachments require separate
checks. See [the deployed model and verification](rgw-network-stability.md#current-load-memory-failover-alarm).

## Relocation

The installed descheduler runs hourly. Its original LowNodeUtilization policy
used CPU/memory thresholds of 0 and targets of 100; logs confirmed no under-
or over-utilized nodes and no balancing. This needs a reviewed policy rather
than simply a more frequent schedule.

The reviewed policy runs every 15 minutes, uses Kubernetes Metrics, and
requires a node above 55% memory and another below 35% before utilization
balancing. It allows at most one eviction per node/namespace and two per run.
Only the replicated homepage/portfolio application labels in productivity/web
are eligible, with age at least 30 minutes, at least two replicas, a PDB and
no PVC. Node-local and critical pods retain their default protections.

The policy-level nodeSelector selects `homelab.rcrumana.xyz/node-plane=storage`,
covering all four Evas after the approved removal of Eva 4's storage reservation. Sparks are excluded from both metrics and evictions. In 0.36,
the source code applies this selector to the node informer and strategy input;
the README table describing it as only a pre-eviction filter is stale. There
is no --node-selector CLI flag in this version. A read-only dry run verified
exactly Eva 1–4 were sampled and all application pod UIDs remained intact.
Placement and the policy pool were expanded together; the Sparks remain excluded.
Do not make an ineligible empty node drive evictions. Descheduler evicts; Kubernetes then
schedules a replacement. It does not move memory or guarantee a destination.

Resource resizing and relocation solve different problems. VPA corrects the
scheduler's requests; relocation can move eligible pods after placement rules
permit another host. Neither overrides a taint, hard affinity or an unavailable
storage attachment. Aim for bounded pressure and one-host failure tolerance,
not exact equality or constant eviction to chase small differences.

## Upgrade gates

1. Confirm independent Vault recovery and verified data/etcd snapshots.
2. Upgrade networking before booting a kernel it must support. The Linux 7.3
   canary exposed Cilium 1.18.4's upstream BPF-probe bug; it was rolled back.
3. Check Node Ready **and** Cilium, Envoy, CSI driver registration, Linkerd CNI and a PVC-backed
   application before moving to the next host.
4. Maintain one storage/control host at a time; wait for Ceph clean PGs, Vault
   quorum, PostgreSQL replicas and application health between nodes.
5. Apply application/operator upgrades in compatible groups with artifact
   availability and architecture verified before changing desired versions.
6. Retain safe patch-update automation with alerts and rollback procedures.
   Full-cluster power recovery and a restore test are separate from ordinary
   pod readiness and must not be claimed without actually testing them.

The two-rank Spark inference workload and deliberate singletons currently have
maintenance interruptions. The goal is routine, recoverable maintenance with
low operator involvement; extra replicas alone cannot promise zero outages.

PostgreSQL reconciliation now has two controllers on separate control-plane
hosts, with a minimum-one PDB and a rollout that replaces one at a time.
IfNotPresent avoids requiring Harbor authentication for a cached controller
restart while the PostgreSQL primary behind Harbor is switching. Pre-pull
new operator images to every eligible host before changing versions.
