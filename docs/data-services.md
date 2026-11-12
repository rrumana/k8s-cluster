# Data services

Definitions live under
[data-definitions](../cluster/platform/base/data/data-definitions);
operators live beside them under `data-operators`. Keep application replication,
Ceph replication and independently recoverable backups distinct. Current backup
holds and storage-class contracts are in [storage-backups.md](storage-backups.md).

## PostgreSQL

Five CloudNativePG clusters separate platform, AI, media, productivity and other
applications. Each has three instances on distinct Evas, separate data/WAL
claims and a CNPG-managed primary service. Clients use `<cluster>-rw`, not a
particular Pod IP. `pg-media` uses the VectorChord image required by Immich;
do not replace it with the ordinary PostgreSQL image during routine updates.

Synchronous replication prefers one synchronous replica with durability
`preferred`; this is not a promise of synchronous acknowledgement when no
eligible replica is available. Database roles and applications' Vault
credentials must agree. Changing a Secret alone does not necessarily change
the database role password; follow the owning Cluster/Database definitions.

Authentik has a deliberate exception: CNPG manages the primary-tracking Service
`pg-platform-authentik-rw` at reserved ClusterIP `10.45.0.32`. Authentik's host
alias maps the usual database hostname to that Service to avoid a demonstrated
DNS dependency. Preserve the Service reservation, name, TLS hostname and
Linkerd opaque-port annotation when rebuilding it. It must never become a
fixed primary Pod IP.

For maintenance, require three Ready instances and functioning replication
before moving to another host. The primary PDB intentionally prevents eviction
without a switchover; a warning about it is not permission to delete the PDB.
Verify application connections after operator or image changes. For a major
upgrade, rehearse restore and migrations with the required extensions, then
take a fresh independent database recovery point. An older image cannot undo
a migrated database. Scheduled backups and WAL archiving remain on hold.

## Valkey

| Store | Persistence | Discovery/failover contract |
| --- | --- | --- |
| AI | AOF; persistent data and Sentinel state | Three nodes, Sentinel quorum two; Sentinel-aware application client. |
| Gitea | AOF; persistent data | Three nodes, authenticated Sentinel quorum two. Sentinel state itself is not persistent. |
| Cache | None | Plain primary service; cache resets are acceptable. |
| Queue | AOF | Plain primary service; replicas do not provide automatic primary promotion. |

All stores spread their three data instances across Evas. Cache/queue use
`valkey-{cache,queue}-primary.databases.svc.cluster.local:6379`. AI Sentinel
does not have a separate password because its client cannot supply one; data
connections are authenticated and network access is restricted. Do not copy
that exception to Gitea or use a cache eviction policy for durable queues.

Before changing these stores, verify authenticated access, one primary and two
connected replicas, AOF/data claims where required, and Sentinel quorum where
enabled. A rolling Sentinel check does not establish complete power-loss
recovery, especially for Gitea's nonpersistent Sentinel state. Establish and verify
an independent RDB/AOF recovery point before maintenance; the historical upgrade
archive is not an available recovery source on this PC. Check the actual
`valkey_version`; `redis_version` is a compatibility value.

## Qdrant

Qdrant has three internal peers, separate data/snapshot claims and no public
route. Defaults are two collection replicas and one acknowledged write; choose
explicit collection consistency when the application needs stronger guarantees.
Clients need the Pod label `qdrant.rcrumana.xyz/client: "true"`, a purpose-specific
API credential, and the private CA from `qdrant-tls`. Use HTTPS at
`qdrant.databases.svc.cluster.local:6333` or TLS gRPC on port 6334. Ordinary
applications must not receive the administrator key.

REST certificates reload from disk, but gRPC/peer transports need a controlled
rolling restart on certificate renewal; environment-based API-key changes also
require one. Increment `podAnnotations.qdrant.rcrumana.xyz/rollout-revision` in
[values.yaml](../cluster/platform/base/data/data-definitions/qdrant/values.yaml)
through Git and confirm peer/collection recovery between Pods. A snapshot PVC
shares Ceph's failure domain and VolSync remains paused.

## Search engines

OpenSearch serves operational logs and rebuildable Gitea indexes; Elasticsearch
is a separate singleton productivity service. Their storage, native snapshots,
retention and upgrade/recovery constraints are in
[observability.md](observability.md). Neither service should be recovered by
starting an older binary against already upgraded data files.
