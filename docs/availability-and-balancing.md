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

All 21 existing VPAs were `Off` and only the recommender was installed. Changing
the VPA mode alone cannot supply the missing updater or admission controller.
Deploy a complete, version-matched VPA stack before enabling automatic updates.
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
Ceph recovery and workload bursts. Eva 4 currently has no OSD data drives;
its unusually low memory usage will change when those four OSDs arrive.

## Relocation

The installed descheduler runs hourly. Its original LowNodeUtilization policy
used CPU/memory thresholds of 0 and targets of 100; logs confirmed no under-
or over-utilized nodes and no balancing. This needs a reviewed policy rather
than simply a more frequent schedule.

Use an Eva-only CLI node selector, real utilization metrics, hysteresis, a
minimum pod age, and small eviction budgets. Retain nodeFit and PDB checks.
Begin with opted-in replicated stateless applications; protect PVC-backed,
node-local, critical and singleton workloads. First run the exact policy in
dry-run mode and inspect its candidates. Descheduler evicts; Kubernetes then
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
3. Check Node Ready **and** Cilium, Envoy, CSI, Linkerd CNI and a PVC-backed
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
