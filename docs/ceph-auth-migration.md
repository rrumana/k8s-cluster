# Ceph client cipher migration

The November 2026 audit found healthy storage (12 OSDs up/in, 417 clean PGs)
with three unmuted authentication warnings. Core daemon/admin/MDS keys already
use AES256K. Remaining AES accounts were four CSI generation-1 users, the live
NFS daemon/export, an old storage-lab NFS account and the mirror-peer user.

Recovery material is private on the administration PC under
`~/cluster-migration-state/ceph-auth-20261107`: native auth export, key-type
inventory, Rook secrets/resources, and export definitions. Never commit keys.

## CSI and mirror peer

All six nodes run kernel 7.0 or newer, without FIPS enforcement, and Ceph-CSI is
3.18.1. Ceph is 20.2.5 and Rook is 1.21.2. These meet the upstream prerequisites
for AES256K kernel mounts. Mirroring is disabled in both RBD pools.

The first source change requests CSI generation 2 / AES256K while retaining
one prior generation. Existing mounts continue to use generation 1. The unused
mirror-peer user is separately rotated through Rook's supported configuration.

Before removing any prior keys, prove fresh RBD and CephFS mounts on both Eva
and Spark hardware with disposable canary volumes. Then refresh existing CSI
mounts in controlled rolling application moves. Preserve workload PDBs and
storage availability; Ceph OSD host-path workloads do not need eviction for a
PVC credential refresh. Confirm all kernel client identities have migrated
before setting `keepPriorKeyCountMax: 0`.

If compatibility fails, preserve existing keys. Rook supports returning CSI to
`keyType: aes` with another forward generation and enough retained generations;
never decrease `keyGeneration` or revoke keys still used by mounted volumes.

## NFS and final restriction

The installed Ceph 20.2.5 NFS CLI has no `nfs cluster rotate-key` command. The
newer upstream CLI is not an applicable recipe for this installed version.
Its export user key is stored in a RADOS export object, and the daemon key is
also stored in a Kubernetes Secret. Rotating either identity without updating
its consumers is unsafe. Preserve export ID, pseudo path and backing path in
any migration. Validate any installed-version procedure in isolation first.

Keep all three warnings visible until their causes are resolved. Do not set
`allowedCiphers: [aes256k]` until every account and active consumer is verified
compatible, including the NFS export. The current warnings do not indicate
failed disks or unclean PGs.

References: [Rook key migration](https://rook.io/docs/rook/latest-release/Storage-Configuration/Advanced/cephx-key-rotation/),
[installed NFS export implementation](https://github.com/ceph/ceph/blob/v20.2.5/src/pybind/mgr/nfs/export.py).

## Verified migration results

Fresh RBD and CephFS canaries passed on Eva 1 and Spark 1. Every node then
completed a PVC-only rolling drain, respecting PDBs and excluding Ceph OSDs
and host-path AI workloads. Each node reached zero RBD mappings and zero
generation-1 CephFS mounts before returning to scheduling. Applications
recovered between moves; all remaining MDS CSI sessions used generation 2.
The source now retains zero prior CSI generations; Rook owns key retirement.

For NFS, an isolated scratch filesystem export proved the installed-version
procedure from AES to AES256K, including existing-client recovery and a fresh
mount from another node. The production export uses the same sequence:

1. Privately export the two selected auth identities, the daemon Secret and
   the raw RADOS export object. Save the exact public export definition.
2. Rotate the export identity with `ceph auth rotate ENTITY --key-type aes256k`.
3. Feed the unchanged definition to `ceph nfs export apply CLUSTER -i -`.
   In 20.2.5 this retrieves the existing identity's current key and rewrites
   the RADOS export configuration. Verify the stored key matches privately.
4. Rotate the NFS daemon identity, update only its Secret keyring key with a
   resource-version precondition, and restart its deployment. Preserve caps,
   owner references, export ID, pseudo path, backing path and access policy.
5. Verify existing-client recovery and a fresh read/write/sync mount. A
   singleton NFS restart includes the normal server grace/reclaim interval.

Do not restore the entire pre-migration auth database: that would invalidate
new consumers. A rollback must restore the selected identity and its matching
consumer configuration together, with legacy ciphers temporarily permitted.

The retired `storage-lab-nfs` daemon had no CephNFS resource, Pod, Secret
reference, export object or configuration watcher. Its backed-up auth entry
was removed; its old RADOS namespace data was preserved.

`CephNFS.spec.rados` explicitly records the existing `.nfs` pool and
`ceph-nfs-bulk` namespace. This avoids an installed Rook/Ceph integration
problem where a fresh serialized CephNFS omitted the `rados` field and the
NFS manager raised `KeyError: rados`. This does not move the export.

Final policy is `allowedCiphers: [aes256k]`, CSI generation 2 with
`keepPriorKeyCountMax: 0`, and mirror-peer generation 2. All 27 remaining
identities use AES256K. Ceph reported `HEALTH_OK` with no muted checks; all
12 OSDs remained up/in and all 417 PGs were clean (normal scrubbing is allowed).
The resolved checks were `AUTH_INSECURE_CLIENT_KEY_TYPE`,
`AUTH_INSECURE_KEYS_ALLOWED` and `AUTH_INSECURE_KEYS_CREATABLE`.

After enforcing the policy, fresh RBD/CephFS write-and-sync canaries passed on
both hardware types, and a fresh live NFS mount passed read/write/sync. All
scratch Jobs, PVCs, PVs, the isolated CephNFS and scratch subvolume were removed.
The NFS restart recovered the pre-existing test mount after about 38 seconds,
including normal server grace/reclaim. No OSD restart or data rebalance was
needed. Every Argo application was Healthy, including `rook-ceph-cluster`;
all six nodes were Ready and schedulable, all five PostgreSQL clusters had
three ready instances, and all three Vault replicas were unsealed.

Private final auth/Secret/export backups are beside the pre-migration backups.
Fresh verified etcd and Vault snapshots are on the personal PC under
`~/cluster-migration-state/post-ceph-auth-recovery-20261107`; the etcd snapshot
is also retained privately on Eva 1. Prefer these matching final credentials
and snapshots for recovery. Earlier verified backups are retained as requested.

A separate installed-version management-display quirk remains: `ceph nfs
cluster info` may try to resolve Rook's `IP/hostname` host address as DNS.
This does not affect the stable NFS service, export management or tested mounts.
Do not alter node addresses or patch a running manager merely to hide it;
track an upstream Rook/Ceph compatibility fix separately.
