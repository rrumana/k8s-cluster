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

| Active store | Clients | Failover and durability |
| --- | --- | --- |
| Application services (`valkey-apps`) | OpenWebUI DBs 0/1, Immich DB 2, Nextcloud DB 3 | Three nodes on separate Evas. Authenticated Sentinel, persistent Sentinel state, AOF with every-second fsync and one connected replica required for writes. |
| Platform services (`valkey-platform`) | Gitea cache, sessions, queues, locks and pub/sub on DBs 0–4 respectively | Three nodes, AOF and authenticated Sentinel quorum two. Sentinel state itself is ephemeral. |

Applications reach the shared primary at
`valkey-apps-primary.databases.svc.cluster.local:6379`. The chart labels the
elected pod. Each client has its own Vault credential, database ACL and channel
permissions. The shared store uses `noeviction` to protect queues and file
locks. The former cache and queue releases have zero data pods. The old queue
volumes are retained. To roll back a client after new writes, quiesce all its
writers and transfer its current keys and absolute expirations back before
switching its endpoint. Check logical values, key count and replication before
resuming the client. An unpersisted old cache requires the same lock handling.

Gitea discovers the platform primary through the three
`valkey-platform-node-{0,1,2}.valkey-platform-headless.databases.svc.cluster.local:26379`
Sentinels, using the set name `platform`. The application quorum's Sentinel set
is `apps`. The previous quorums' data claims and pre-cutover encrypted RDBs
were retained as recovery points. They contain data from before the clients
switched. Use the active quorum for recovery of subsequent writes.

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

OpenSearch serves operational logs, Gitea, Huly and Nextcloud. The previous
Nextcloud Elasticsearch index and its storage are retained for rollback. Their storage, native snapshots,
retention and upgrade/recovery constraints are in
[observability.md](observability.md). Neither service should be recovered by
starting an older binary against already upgraded data files.

### Nextcloud full-text search

The [private provider](../cluster/apps/productivity/nextcloud/search-provider)
pins the upstream archive by commit and SHA-256. Its patch requires a document
access match for searches and preserves extracted text on permission updates.
The Nextcloud identity can read and write its file and probe indexes. The search
deployment owns the attachment pipeline. Web and cron use the same provider and
trusted CA. Tika listens on pod loopback for large or rejected attachments.
HTTP 422 leaves titles and permissions searchable and records a warning.
Transient parser and OpenSearch failures remain indexing errors.

When updating the provider, verify the upstream source, update both Dockerfile
pins and reapply the patch. Build and push the provider for AMD64 and ARM64.
Pin the resulting manifest-list digest in the Nextcloud values. For example,
on the AMD64 build host with Harbor credentials configured, run from the repo
root with a new private image tag:

```sh
provider_dir=cluster/apps/productivity/nextcloud/search-provider
buildah build --build-arg BUILDPLATFORM=linux/amd64 --platform linux/amd64,linux/arm64 \
  --manifest "$provider_image" "$provider_dir"
buildah manifest push --all --digestfile /tmp/nextcloud-provider.digest \
  "$provider_image" "docker://$provider_image"
```

Run the fixture against the deployed provider and the console suite.

```sh
kubectl -n productivity exec -i deploy/nextcloud -c nextcloud -- \
  su -s /bin/sh www-data -c php \
  < cluster/apps/productivity/nextcloud/search-provider/check-access.php
kubectl -n productivity exec deploy/nextcloud -c nextcloud -- \
  su -s /bin/sh www-data -c 'php occ fulltextsearch:test'
```

To rebuild an inactive backend, copy `isolated-occ.php` to the Nextcloud
container's `/tmp` and run the console as `www-data`. Set `SEARCH_BACKEND` to
`elasticsearch` or `opensearch`. For example, from inside the container:

```sh
su -s /bin/sh www-data -c 'SEARCH_BACKEND=elasticsearch php -d memory_limit=2G /tmp/isolated-occ.php fulltextsearch:index -r --no-interaction "{\"force\":true,\"errors\":\"ignore\",\"provider\":\"files\"}"'
```

The index runner and SQL bookkeeping are shared. Run one rebuild at a time.
For rollback, restrict access during final reconciliation and rebuild the old
index from current Nextcloud files into an empty legacy index. A retained copy
alone can contain deleted files and revoked shares. Verify current document
access, indexing errors and a real search. Change the before-starting hook's
`search_platform` to
`OCA\FullTextSearch_Elasticsearch\Platform\ElasticSearchPlatform`, reconcile
the app and verify the selected backend with `occ config:app:get fulltextsearch
search_platform`.
