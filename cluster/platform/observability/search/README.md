# Logging and search maintenance

Fluent Bit 5.1.5 tails the six nodes into Data Prepper 2.16.0 and the
three-replica OpenSearch cluster. The collectors retain their host-backed tail
databases and filesystem retry buffers across rolling updates. A six-node
synthetic log test verified the complete path after the Fluent Bit update.
Bounded retries are observable; a Ready collector alone does not prove delivery.
Check processed records, dropped records, retry exhaustion and buffer capacity.

After the 3.9 upgrade, all three runtime versions and absence of the temporary
S3 plugin were verified directly. All 63 unexpired pre-upgrade index UUIDs
remained unchanged. Two October 8 indices expired during the window: actual
ISM history, read using the administrator certificate, records successful
deletion of both exact UUIDs after their configured 30-day lifetime. These
expected retention deletions were checked separately from upgrade preservation.

The stable operator 3.0.0 is packaged in chart 3.0.14. Its image follows the
chart's `appVersion`. The native metrics endpoint uses authenticated HTTPS on
8443; the old kube-rbac-proxy sidecar is removed. Keep chart and runtime paired.

The manifests use `opensearch.org/v1`, including all three retention policies.
During migration, keep `legacyAPI.enabled: true`: the chart manages legacy
CRDs as ordinary resources, so disabling it can delete remaining legacy custom
resources. Verify migration, adopt the new resources in GitOps, and only then
retire the old twins. Never delete the new resource to clean up the old twin:
that direction also deletes the old resource. See the upstream
[operator migration guide](https://github.com/opensearch-project/opensearch-k8s-operator/blob/v3.0.0/docs/userguide/migration-guide.md).

The four legacy cluster/policy twins were retired with orphan propagation after
the new resources and live upgrade passed verification. Legacy API serving
remains enabled. On initial GitOps adoption, omitted fields can remain owned
by the migration controller: explicit empty plugin/keystore lists and a one-time
removal of the inherited S3 client keys were required. Verify actual pod specs
and loaded plugins rather than relying on a Synced label alone.

The three 400-GiB data claims are retained. `drainDataNodes: false` lets the
operator restart one replica at a time and reuse its existing local shards,
instead of evacuating and refilling every node. This relies on persistent
storage, healthy replicas and a functioning quorum. It temporarily reduces
available copies; it is unsuitable for emptyDir data. Required anti-affinity
keeps the three replicas on different Evas. This is not permission to restart
multiple search nodes together.

## Native snapshots and independent recovery

OpenSearch 3.9 uses a shared `cephfs-replicated` claim at `/mnt/snapshots`,
registered as `ceph-native`. The 256-GiB claim has `Prune=false`. The process
uses fsGroup 1000 with `OnRootMismatch` for repository permissions. The stock
image needs no downloaded S3 startup plugin. A snapshot on this claim remains
inside the same Ceph failure domain; it does not replace an independent backup
or establish an automatic backup schedule.

Before the operator/engine migration, a native OpenSearch 3.4 snapshot copied
all 61 selected indices (about 70 GiB) to the administration PC. The security
index was excluded and exported separately with `securityadmin.sh`. All 61
indices were restored into an isolated 3.9 instance: historical log counts
matched and all 102,557,677 restored documents were searchable. The test used
prefixed index names and omitted aliases/global state to avoid collisions with
the isolated instance's generated system indices. Current-day counts grew
legitimately during the online snapshot. This proves data readability on 3.9;
it is not a complete production configuration/security cutover rehearsal.

Private recovery artifacts live on `192.168.1.10` under
`~/cluster-migration-state/search-upgrade-20261106/`. Retain the native S3
service's **entire data directory**, credentials, service configuration and
restart plan, alongside the security export and namespace/configuration
baselines. Deleting only the live repository registration does not delete this
backup. Preserve the verified recovery runtime archives as well; their receipts
record architecture, digests and checksums. Keep these artifacts private and
outside Git. The PC remains the temporary independent destination until
permanent backup storage is available.

An engine downgrade against upgraded data files is not a rollback procedure.
Recovery requires restoring the verified snapshot and saved security/configuration
into a compatible fresh cluster. Do not wipe or replace existing claims to
perform an ordinary rolling update.
