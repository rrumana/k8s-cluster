# Harbor

Harbor uses the vendored upstream 1.19.4 chart and Harbor 2.15.4 images.
The internal key-value store uses the chart's matching Valkey image. Existing
registry, jobservice, Trivy and Redis PVCs are retained, including the Redis
data mount at `/var/lib/redis`.

Harbor is exposed at `https://harbor.rcrumana.xyz` and uses the shared
`pg-platform-rw.databases.svc.cluster.local` PostgreSQL service. Bootstrap
requires a `harbor` database and role matching the Vault database credential:

- `apps/harbor/core`: `HARBOR_ADMIN_PASSWORD` and a stable 16-character `secretKey`.
- `apps/harbor/database`: `password` for the PostgreSQL `harbor` role.

Persistence uses `ceph-block-critical` and the `Recreate` strategy for RWO
components. ChartMuseum is disabled; charts are stored as OCI artifacts.

Bootstrap images use upstream Docker Hub references with immutable digests.
Preload all eight exact images on every Eva before changing Harbor itself.
The registry must be able to start while it is unavailable to image pulls.

The November 6 upgrade first restored the full PostgreSQL database into an
isolated fixture and ran the actual new core migrator. Schema 181 and all
original project, repository, artifact, tag, user and robot-account IDs passed.
The new Valkey binary also validated the actual saved Redis RDB.

For production, core, registry, jobservice and exporter replicas were stopped
before taking a fresh database archive, saved Redis RDB, private configuration
backup and snapshots of all four PVCs. The explicit migration Job completed
with schema 181 clean before normal replicas were restored. All ten existing
Secret UIDs and contents were retained; authenticated image and OCI Helm-chart
manifest/blob reads passed after rollout.

Recovery artifacts are retained on the personal PC under
`~/cluster-migration-state/harbor-upgrade-20261106`. The matched pre-upgrade
database is `before-production-2154.dump`. Storage snapshots have the
`maintenance.rcrumana.xyz/recovery=harbor-2154-20261106` label. Those snapshots
remain on the same Ceph cluster; an independent registry archive is only
verified when `independent-registry-backup-verified.json` exists on the PC.
The November 6 archive completed with 153,626,878,421 bytes and 31,006 entries;
its full readback and SHA-256 check passed. Retain it and the matched database
backup until permanent independent storage is available.
Do not downgrade the binary against the migrated database: restore a matched
database/storage recovery set when a schema rollback is necessary.
