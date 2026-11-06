# Immich

The server and machine-learning service use Immich 3.3.6. The server runs on
an Eva; machine learning runs on Spark 2 with its existing shared GPU allocation
and model-cache PVC. Both deployments remain singletons using `Recreate`.

## ARM64 CUDA image

The official 3.3.6 CUDA image is amd64-only. Build
`scripts/media/spark/Dockerfile.immich` on a native ARM64 worker and pin the
published digest. It combines the upstream application and environment with
CUDA 13.0.3, cuDNN, GPU ONNX Runtime 1.30.0 and UV 0.13.7.

Use the pinned Python 3.13.16 Bookworm runtime: its OpenSSL ABI is compatible
with the CUDA Ubuntu 24.04 image. Copying the Python runtime from the upstream
application image caused an OpenSSL startup error. The build checks SSL and
application imports. Before rollout, also test the full service's `/ping` and
an actual CUDA operation with CPU fallback disabled. An advertised CUDA
provider alone does not prove either complete application startup or GPU use.

After rollout, test a cached model through the server-to-ML service path.
The 3.3.6 prediction response serializes its `clip` vector as a JSON string;
decode that field before checking its dimensions and finite values.

## Upgrade and recovery

Before the November 6 upgrade, the full database was restored into an isolated
PostgreSQL 18.6/VectorChord fixture and migrated without production storage or
network access. Users, assets, albums, people, face assignments and embedding
identities were checked. The documented empty-password and empty-OAuth-ID to
NULL migrations are normalized when comparing account fingerprints.

Both production deployments were stopped before capturing the independent
database archive, private configuration and matched photos/model-cache storage
snapshots. These recovery files are retained on the personal PC under
`~/cluster-migration-state/immich336-20261106`. Snapshots in `media` carry
`maintenance.rcrumana.xyz/recovery=immich336-20261106`.

The database archive is independent of Ceph; these storage snapshots are not.
They do not replace a separate backup of the photo library. A schema rollback
requires restoring the matched database and storage recovery set, rather than
starting an older server against the migrated database.

Production retained all six users, 51,334 assets, six albums, 1,274 people,
10,278 face assignments and their original fingerprints. Original media sample
sizes, PVC identities and login/configuration Secrets were verified. The
optional face-recognition reset and cluster-group merge were not run; neither
is required for this upgrade.
