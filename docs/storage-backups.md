# Storage and backups

Rook owns Ceph resources; NixOS owns host boot disks and storage prerequisites.
The explicit device inventory in
[ceph-cluster.yaml](../cluster/platform/base/storage/rook-ceph/cluster/ceph-cluster.yaml)
declares **15 NVMe OSDs across four Evas**: four each on Eva 1–3 and three on
Eva 4. Never put these devices in a host Disko layout. Inspect live OSD state
before maintenance rather than assuming the declared inventory is healthy.

Block, file and object interfaces converge on the same Ceph storage. Replicas
and EC shards span hosts inside this failure domain; device backups in RGW do
not provide an independent backup of the cluster that stores them.

```mermaid
flowchart LR
    Devices["Device Restic clients"]
    subgraph Cluster["Live cluster / one Ceph failure domain"]
        Apps["Kubernetes applications"] -->|"block PVCs"| RBD["RBD / two or three copies"]
        Apps -->|"shared filesystem PVCs"| FS["CephFS / replicated and EC bulk pools"]
        RGW["RGW backups bucket"] --> Objects["Dedicated RGW pools / EC data and replicated metadata"]
        RBD --> OSD[("15 NVMe OSDs / four Evas")]
        FS --> OSD
        Objects --> OSD
    end
    Devices -->|"HTTPS S3 / separate repository prefixes"| RGW
```

The RGW path is configured in the
[object store](../cluster/platform/base/storage/rook-ceph/cluster/ceph-object-store-backups.yaml);
it is not evidence of a completed client backup. VolSync is paused and CNPG
backup schedules are suspended. No independent NAS or working emergency
household export is present; independent cluster recovery remains incomplete.

## Storage contracts

| Storage | Durability and intended use |
| --- | --- |
| `ceph-block-critical` | Three host-separated copies for singleton application state. |
| `ceph-block-app-replicated` | Two host-separated copies beneath applications with their own replication, including PostgreSQL and OpenSearch. |
| `cephfs-replicated` | Shared filesystem with three copies; application state and native snapshot repositories. |
| `cephfs-bulk`, `cephfs-bulk-retain` | EC 2+1 media data; `Retain` preserves the backing volume after claim deletion. |
| RGW `backups` | Separate EC 2+1 object data pool and three-copy metadata; household device repositories. |

The retained filesystem is `cephfs`. Its first/default data pool stays
replicated; the bulk pool is a separate data pool in that filesystem. RGW does
not reuse the CephFS bulk pool. EC profiles require enough distinct OSD hosts
for their shards; changing shard counts requires a pool/data migration.

Ceph uses the LAN for public and cluster traffic. OSD memory reservations and
scrub/recovery settings are deliberate host-capacity constraints. Change them
in the CephCluster, then verify client latency and clean PGs. Do not increase
scrub concurrency simply to clear a backlog. Cephx is restricted to AES256K;
replacement CSI/NFS clients must support the declared key generation.

Each OSD requests 5 GiB and retains an 8 GiB memory limit. Rook also sets the OSD
memory target to 5 GiB; verify the effective target after image or resource
changes. The smaller reservation leaves room for applications and replacement
DaemonSet pods while retaining burst capacity. Budget actual host memory as well
as requests, since multiple OSDs can exceed their reservations together. Rook's
`osdMaxUpdatesInParallel: 1` serializes OSD updates.

Media's retained PVC and static torrent aliases refer to the same subvolume.
Their immutable root path, mount options and NFS relationship are covered in
[media.md](media.md). A new claim with the same display name is not proof that
the old data was rebound.

## What is actually backed up

| Mechanism | Current protection and limitation |
| --- | --- |
| Workstation Restic | NixOS schedules nightly encrypted backups to RGW and a monthly full read check. The shared engine is `nixos-machines/modules/common/backups.nix`, with its existing job preserved by `modules/workstation/backups.nix`. |
| iPhone archive Restic | Separate repository for completed Finder/MobileSync backups; client workflow is in [recovery.md](recovery.md). An unfinished Finder folder is not a restorable phone backup. |
| VolSync | All deployed ReplicationSources are paused by the [Kustomize safety patch](../cluster/platform/base/backup/volsync/replicationsources/kustomization.yaml), including Gitea. A declared schedule is not a completed backup. |
| PostgreSQL | All five ScheduledBackups are suspended and WAL archiving is held while object-store backup configuration is absent. Three database instances do not provide point-in-time recovery. |
| Ceph/native snapshots | Useful recovery points inside the same cluster. They do not survive loss of the Ceph cluster. |
| Independent cluster recovery | Incomplete: no NAS or working emergency household export. Historical application archive paths are not an established current recovery set. |

The household bucket does **not** remove the VolSync/CNPG hold: it resides on
the cluster being protected. Renovate proposes dependency updates. Stateful upgrades use separately verified
recovery points. Before enabling cluster backup schedules, provide an
independent destination, credentials, an initial completed backup and an actual
restore test. Preserve existing recovery copies until replacement protection
has passed those checks. See [data-services.md](data-services.md),
[media.md](media.md), [observability.md](observability.md) and
[delivery.md](delivery.md) for matched application restore requirements.

## Household RGW repositories

The private endpoint is `https://s3.rcrumana.xyz`, bucket `backups`, region
`us-east-1`, with path-style S3 addressing. HAProxy terminates trusted HTTPS;
RGW's provisioning endpoint remains internal HTTP. Do not advertise ingress
HTTPS as Rook's internal endpoint: the pinned provisioner mishandles that TLS
flag. Browser forward authentication and URL rewrites must stay off S3 routes.

| Client | Repository suffix | RGW identity |
| --- | --- | --- |
| Workstation | `backups/restic/nixos-desktop` | `backup-nixos-desktop` |
| Kaylee iPhone archives | `backups/restic/iphone-kaylee` | `backup-iphone-kaylee` |

The full Restic URL starts with `s3:https://s3.rcrumana.xyz/`. Each device gets
its own identity, prefix and encryption password. The generated device Secrets
are `rook-ceph-object-user-backups-<identity>` with `AccessKey` and `SecretKey`.
The `backups` Secret contains bucket-owner credentials; reserve it for recovery
and administration. Add identities and prefix-policy statements through Git.

Bucket claims/classes use `Retain`, and the store preserves its pools. These
deletion guards do not make objects immutable. Repository clients own retention
and pruning; no bucket-wide expiration or Object Lock is configured. Keep
credentials and encryption passwords independently recoverable outside the
cluster. iPhone recovery records use Vault
`kv/backups/devices/iphone-kaylee/{s3,restic}`; initial password seeding uses
`IfNotExists` and must not be treated as a rotation mechanism.

Verify access with the device identity: it must reach its own prefix and fail
to list the bucket root or another device's prefix. Then run Restic's full
read check and restore a specific snapshot to scratch storage, comparing
contents, metadata and symlinks. Never delete/recreate the OBC to repair access.
For toolbox administration select realm/zone `backups` explicitly; full
`radosgw-admin` user/zone output can contain credentials.

## Maintenance checks

Check Ceph health, PG state, OSD up/in inventory, monitor quorum and dependent
applications before and after one-host-at-a-time work. Keep CSI, operator and
Ceph versions compatible; update dependent clients before enforcing new auth
requirements. Storage deletion protection is a last barrier, not permission to
delete claims during troubleshooting.

RGW and Ceph share host/network capacity with applications. The retained
network controls use `fq`, Eva RX-ring reconciliation and narrowly scoped
user-process LAN CUBIC; the host default remains BBR. There is no storage source
cap. Kernel CephFS/RBD sockets are outside the user-FD policy. Sustained bulk
transfers can still expose latency and packet-loss limits; inspect application
health as well as S3 throughput. See [operations.md](operations.md).
