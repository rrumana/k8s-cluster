# Observability

[Monitoring](../cluster/platform/observability/monitoring) owns Prometheus,
Alertmanager, Grafana, dashboards and alert rules.
[Search](../cluster/platform/observability/search) owns the logging pipeline and
OpenSearch. Readiness and Argo sync alone do not establish that collection,
delivery, queries or notifications work end to end.

## Metrics and alerts

Prometheus retains bounded history on a critical PVC. Check historical queries
as well as current targets after an upgrade. Grafana's retained database owns
users and settings; its bootstrap admin Secret may no longer match a password
changed interactively. Preserve that database and provisioned data-source
credentials during recovery.

Scheduler, controller-manager and etcd metrics on all three control-plane hosts
are enabled with bearer authentication and verified CA/IP-SAN TLS. Etcd is
served through the scoped node-loopback proxy on port 12381; scheduler and
controller use 10259/10257. The proxy receives leaf serving material, not CA
signing or etcd/admin client keys. Keep the nine targets healthy without
disabling TLS verification or opening unauthenticated host metrics.

Sparks have a separate node-exporter ServiceMonitor that excludes the blocking
`cpufreq` collector. The ordinary monitor drops Sparks while the separate one
selects them; preserve both halves together to avoid missing or duplicate
targets. Other Spark host metrics and Eva CPU-frequency metrics remain enabled.

Alertmanager gets Mailgun credentials through External Secrets, uses verified
STARTTLS, and routes warning/critical alerts to the administrator. Watchdog and
InfoInhibitor are discarded; an external dead-man receiver remains outstanding.
Test actual notification receipt after changing delivery configuration.

Capacity rules distinguish the Eva application pool from dedicated Spark
capacity, and compare both requests and observed memory against surviving-host
capacity. They are planning signals: placement, local volumes, PDBs and shared
GPU memory can still prevent failover. The CronJob failure rule considers the
latest scheduled attempt so recovered historical failures do not page forever.

A reachable Ceph manager can serve a frozen metrics cache. Keep Rook's scrape
interval and Ceph's collection interval aligned, and check the collector-stall
alert before interpreting unchanged dashboard data as an idle cluster.

## Logs and API audit

Fluent Bit tails all six nodes into Data Prepper and OpenSearch. Tail cursors
and filesystem retry buffers persist under host `/var/lib/fluent-bit` across
Pod replacement. Retries are bounded by buffer capacity even when retry count
is unlimited. Check processed records, exhausted retries, drops, buffer space
and a fresh indexed event from each node before declaring delivery healthy.

Control-plane hosts retain bounded Metadata audit logs locally at
`/var/log/kubernetes/audit/audit.log`. Fluent Bit forwards writes and all Secret
accesses as `stream=kubernetes-audit`, with event fields under
`kubernetes_audit` and the source node recorded. Other reads remain local.
Request/response bodies and free-form annotations are stripped centrally; do
not expand audit payloads or raw label collection without reviewing disclosure
and dotted-field mapping conflicts.

OpenSearch retention policies intentionally delete `logs-*`,
`security-auditlog-*` and `top_queries-*` after 30 days. Distinguish expected
retention from unexplained data loss. Gitea issue/code indexes are separate and
rebuildable; their application credential is restricted to those index families.

## Search maintenance and recovery

OpenSearch has three retained data claims on separate Evas.
`drainDataNodes: false` reuses local shards during sequential restarts instead
of evacuating every node. This depends on persistent data, healthy replicas and
quorum; it does not permit simultaneous restarts. The operator uses
`opensearch.org/v1`; legacy API serving remains enabled. Do not disable it or
delete migration twins casually: controller/CRD deletion can cascade to data.
Verify actual Pod specs/plugins after adopting resources, not just sync status.

OpenSearch's shared snapshot repository is `ceph-native` at `/mnt/snapshots`.
The stock engine uses this CephFS repository without a downloaded S3 startup
plugin. Elasticsearch is a separate single-node service with its own native
snapshot claim and `path.repo`. Yellow Elasticsearch health from unassigned
replicas does not provide HA or imply a new failure on this singleton.

Use each engine's snapshot API to recover into a compatible fresh instance;
do not replace live data files or downgrade a binary against upgraded storage.
OpenSearch security configuration needs its separate export. Preserve the
whole native repository and the matched credentials/configuration, not selected
files from inside it. Restore/search tests must cover application index counts
and security behavior as well as snapshot readability.

Verified private recovery sets are retained on the PC under
`~/cluster-migration-state/search-upgrade-20261106`. Preserve the entire
temporary native S3 service data/configuration and recovery runtime archives
with its security export. These PC copies are independent; the in-cluster
native snapshot claims are not. There is no automatic independent search
backup guarantee; see [storage-backups.md](storage-backups.md).
