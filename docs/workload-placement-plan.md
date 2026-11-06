# Workload Placement Plan

Approved placement contract, updated 2026-11-06. Kubernetes schedules new pods
against requests and placement constraints; adding capacity does not move healthy
running pods automatically. See [availability and balancing](availability-and-balancing.md)
for VPA, disruption budgets and relocation limits.

## Node pools

| Pool | Nodes | Responsibilities |
| --- | --- | --- |
| Control plane | Eva 1–3 | Three etcd voters, API servers, controller managers, schedulers and API VIP; selected platform controllers |
| General applications and storage | Eva 1–4 | CPU applications, databases, search, registry and Ceph services, subject to each workload's device and spread requirements |
| Accelerator | Spark 1–2 | Distributed inference, explicitly admitted NVIDIA workloads and required node agents |

All four Evas are Minisforum MS-A2 hosts with 64 GB RAM and 10 Gb networking.
Eva 4 remains a worker; opening general scheduling does not promote it. Melchior,
Casper and Balthasar are retired. The Sparks retain their accelerator taints and
must not contribute samples to Eva utilization balancing.

Ceph currently has **12 OSDs and 36 TB raw capacity** on Eva 1–3. Eva 4's four
OSD drives have not arrived. Its boot disk must never be automatically claimed
as an OSD. The planned 16-OSD, 48-TB cluster is not the current configuration.

## Labels and admission

Every Eva has:

```text
node-role.kubernetes.io/storage=
homelab.rcrumana.xyz/node-plane=storage
homelab.rcrumana.xyz/storage-tier=nvme
homelab.rcrumana.xyz/media-accel=amd-vaapi
```

The general application/storage pool selector is:

```yaml
nodeSelector:
  homelab.rcrumana.xyz/node-plane: storage
```

The standard `node-role.kubernetes.io/control-plane` label exists only on Eva
1–3 and selects control-plane-specific components. Kubeadm owns promotion;
never promote a worker by merely adding that label.

The former `homelab.rcrumana.xyz/storage=true:NoSchedule` reservation is removed
from all four Evas. The NixOS repository's `label-storage-node.sh` preserves this
policy on future joins. Existing storage tolerations are harmless but no longer
necessary for Eva placement. They do not authorize disk discovery or formatting.

Sparks have `node-plane=accelerator` and retain
`homelab.rcrumana.xyz/accelerator=nvidia-gb10:NoSchedule`. Only explicitly
reviewed accelerator workloads may tolerate that reservation. Network, CNI,
CSI, logging and metrics node agents still run where required.

## Availability and spread

| Workload class | Policy |
| --- | --- |
| etcd and Vault | Three voters on distinct control-plane Evas; one disruption at a time |
| PostgreSQL, Qdrant, OpenSearch, Valkey/Sentinel | Preserve existing three-instance consensus/failover arrangements and host separation; use operator-controlled failover |
| Open WebUI, production portfolio, both homepages | Two replicas on different hosts, minimum-one PDB and readiness checks |
| Gitea and other replicated application services | Preserve their reviewed replica count and hostname separation; general pool placement |
| Linkerd destination, identity, proxy injector | Two replicas each, hostname separation, minimum-one availability during maintenance |
| PostgreSQL operator | Two controllers on distinct control hosts; only the leader reconciles |
| Ingress | Retain three replicas |
| Staging portfolio and deliberate singletons | Accept a restart interruption; staging permits its single pod to be evicted |

Hard anti-affinity and topology spread should select a pool rather than individual
hostnames. Use node-specific placement for actual device ownership or an explicit
IO/thermal constraint. Do not reduce consensus voters merely because an HTTP
application can use two replicas. PDBs govern voluntary eviction, not node failure
or every controller rollout strategy.

Application selectors still being transitioned are changed in their respective
reviewed rollouts. Selected platform controllers can retain explicit placement on
Eva 1–3. General placement does not require moving every infrastructure controller.

## Resource sizing and relocation

VPA 1.8.1 actively adjusts bounded CPU and memory requests for both homepages,
production/staging portfolio and Qdrant. It uses in-place requests-only updates,
leaves hard limits intact, excludes proxies and cannot evict/delete pods. The
other 16 VPAs remain Off. Fixed heaps, storage caches and accelerator memory
require application-specific review.

Qdrant retains three replicas and 8 GiB hard limits. Its request floor is 1 GiB
and VPA request ceiling is 4 GiB. Lower requests release scheduler reservations,
not actual RAM. Ceph OSD budgets remain 8 GiB: observed seven-day working-set
peaks were approximately 3.8–5.6 GiB. Eva 4's future OSDs will consume some of its
currently available headroom.

The descheduler samples `node-plane=storage`, selecting all four Evas and excluding
both Sparks. Its CronJob may itself remain on a control host. It runs every 15
minutes with a 55% high-memory and 35% low-memory trigger. At most two eligible
pods may be evicted per run, one per host and namespace. Eligibility is limited
to replicated homepage/portfolio applications with a PDB, no PVC, at least two
replicas and age 30 minutes. Node-fit and critical/local pod protections remain.
The duplicate-placement pass uses the same protections. Kubernetes chooses the
replacement host; the descheduler does not guarantee a destination.

Do not move databases, storage daemons or single-writer applications through the
stateless relocation allowlist. Assess actual RAM, requests, limits, host overhead
and failure headroom separately. Avoid continual movement to chase small usage
differences. Distribute PostgreSQL primaries through controlled switchovers if
measurements justify it, rather than hard-pinning instance ordinals.

## Storage and media IO rules

RBD and CephFS clients can use existing storage over 10 Gb before a new host has
OSDs. Promotion or a new scheduling policy does not require reinstalling nodes,
recreating OSDs or refilling their drives.

The current ARR/qBittorrent instance is a single writer on Eva 3. Its
`media-library-bulk-torrent-eva-3` static alias selects the same EC 2:1 CephFS
subvolume as canonical `media-library-bulk`, with `noatime` and bounded
`rasize=131072`. Sequential media consumers use the canonical claim. The old
replicated-filesystem `read_from_replica=localize` and `crush_location` options do
not apply to EC stripes. Do not start a duplicate seeding instance to rebalance.

Moving qBittorrent to another Eva requires a reviewed static alias with matching
node affinity and the same mount options, then changing the selector and claim
together. Plex's preferred Eva 2 placement and other explicitly reviewed device
preferences remain until separately changed. Keep incomplete downloads, transcode
scratch, model/compiler caches and reconstructible temporary data local.

Bulk data movers must be standalone, restart-safe/checkpointed Jobs with an
explicit eligible pool and suitable host spreading. Check source/target paths,
NIC headroom and Ceph load first. The earlier migrations demonstrated that
missing placement constraints can send a mover to the wrong host; PVC placement
alone does not select a client node. Avoid non-resumable migrations in steady-state
Deployment init containers.

## Accelerator boundaries

The two-Spark inference service depends on both ranks; tensor parallelism is not
runtime HA. Each GB10 advertises three time-sliced GPU claims for reviewed shared
workloads, without GPU-memory or fault isolation. Keep durable application state
on Ceph/PostgreSQL/Valkey/Qdrant, not Spark scratch. See the
[accelerator plan](gb10-accelerator-plan.md) and [AI design](ai-redesign.md) for
runtime qualification and coexistence constraints.

## Change validation

Before a host drain or reboot, verify capacity on the remaining eligible hosts,
etcd/Vault quorum, Ceph PG health and PostgreSQL replica readiness. After placement
changes, verify controller readiness, actual host spread, existing PVC/PV identities,
application endpoints and AI inference. Test descheduler policy with a read-only
account before widening it. Preserve independent recovery backups; paused backup
schedules must not be resumed against the retired NAS.
