# Elasticsearch

Elasticsearch uses the mirrored, digest-pinned 9.5.6 image and the existing
8-GiB critical data PVC. This is a single-node search service. Its existing
indices request replicas, so internal health is yellow with unassigned
replicas; that was also the state before the patch update. The deployment is
not a multi-node HA cluster.

The separate `elasticsearch-native-backups` CephFS claim supplies `path.repo`.
Both PVCs precede the deployment in Argo sync order. The backup claim opts out
of ordinary Argo pruning and does not change the data claim's identity.

Before upgrading, the native snapshot API captured all shards and global
state. A read-only repository archive was copied to the independent PC and
fully read back with a SHA-256 check. The archive was then extracted into an
isolated empty filesystem and restored on 9.5.6 with no production volume or
external network access. All application index counts matched; Elasticsearch's
own deprecation-log stream gained two operational records during the checks.

A second native snapshot and independent archive immediately preceded the
production update. Recovery artifacts are under
`~/cluster-migration-state/search-upgrade-20261106` on the PC. Use
`elasticsearch-native-backup-final-verified.json` and its matched
`elasticsearch-before-956-final-native-repository.tar.gz` for the final
pre-upgrade recovery point. Keep the repository contents together and use
Elasticsearch's snapshot API for restoration rather than replacing live data
files.

Production retained its cluster UUID, all ten existing index UUIDs and the
original data PVC/PV. The snapshot remained readable, document counts did not
decrease, and an isolated canary index passed write, refresh and search before
being deleted. The CephFS repository alone is not an independent backup; the
verified PC copy is.
