# Valkey

The four stores use chart 6.3.13 and the standard Bitnami Valkey 9.1.2 data
image. AI and Gitea use Sentinel 9.1.3; exporters use 1.97.0. Images are digest
pinned and mirrored before rollout. `INFO server` reports the actual release
as `valkey_version`; `redis_version` is a compatibility value.

Upstream Valkey 9.1.3 is newer than the available Bitnami data image. Keep the
standard package and track its next release through Renovate, as chosen for
this maintenance window. A custom database image is not maintained here.

| Store | Data topology | Persistence | Automatic primary failover |
| --- | --- | --- | --- |
| AI | Three instances, Sentinel quorum 2 | AOF, three 8-GiB claims; Sentinel has three 256-MiB claims | Sentinel-aware clients |
| Gitea | Three instances, Sentinel quorum 2 | AOF, three 8-GiB claims | Sentinel-aware clients |
| Cache | One primary, two replicas | None; restart may flush caches | No Sentinel |
| Queue | One primary, two replicas | AOF, existing 20-GiB primary claim and two 20-GiB replica claims | No Sentinel |

Gitea's Sentinel configuration remains nonpersistent. Its full-cluster restart
behavior needs separate review; this rollout verifies rolling updates and
quorum, not a complete power-loss recovery.

All four stores can schedule across the four Evas; Sparks remain excluded.
Required anti-affinity keeps each store's three data instances on different
hosts. Cache and queue use explicit affinity under both `primary` and
`replica`: the previous top-level `podAntiAffinityPreset` was ignored by the
chart, and all three queue instances had landed on Eva 1.

Separate replicas preserve copies of data, but do not add automatic promotion
to cache or queue. Their clients use the plain primary service. A primary
restart causes a brief interruption; a host failure requires that primary to
return or a deliberate recovery. PDBs constrain eviction, not every controller
rollout or host failure.

## Credentials and endpoints

Each `apps/databases/valkey-{ai,gitea,cache,queue}-auth` Vault entry supplies its
`password` through a namespace-local Secret and mounted password file. AI's
Sentinel endpoint deliberately has no separate password because OpenWebUI
cannot provide one; data traffic is authenticated and Sentinel access is
restricted by NetworkPolicy. Gitea's Sentinel endpoint is authenticated.

Plain primary endpoints are:

- `valkey-cache-primary.databases.svc.cluster.local:6379`
- `valkey-queue-primary.databases.svc.cluster.local:6379`

## Recovery and verification

Before upgrading, all four primaries exported native RDB backups to the
independent PC. The target 9.1.2 binary checked and fully restored each RDB in
an isolated container, including a retained canary and two-replica replication
test. Recovery files, original authentication Secrets and private audit data
are retained under `~/cluster-migration-state/valkey-upgrade-20261106`.

Production checks cover three ready instances on distinct Evas, one primary
and two connected replicas, authentication rejection without credentials,
retained Secret/PVC identities, persistent canary survival and replicated new
writes. AI/Gitea additionally check Sentinel quorum. Maintenance canaries are
deleted after verification; cache contents are allowed to expire or flush.
