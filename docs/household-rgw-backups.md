# Household Backups bucket

The permanent household bucket is `backups` (display name **Backups**) at
`https://s3.rcrumana.xyz`. S3 DNS-compatible names use lowercase. This bucket is
for independent encrypted repositories belonging to important household devices;
it is not a shared Restic repository/password for every device.

## Declarative infrastructure

The `rook-ceph-cluster` Argo CD application reconciles
`cluster/platform/base/storage/rook-ceph/cluster` from the authoritative Gitea
`main` branch. RGW, the bucket claim, its retention StorageClass, user identities,
and bucket access policy are declared there. The `shared-ingress` application
reconciles the private TLS endpoint; operator values enable the OBC bucket-policy
field. Do not manually create an alternative bucket or patch a generated policy.

The `backups` CephObjectStore uses dedicated pools:

- RGW data is EC **2+1**, with one shard per OSD host, matching the topology of the
  existing CephFS bulk pool. It does not reuse CephFS's actual RADOS pool.
- Metadata is replicated three times across hosts.
- The existing CephCluster sets the EC stripe unit to 16 KiB. EC optimizations
  are enabled on the new data pool at creation.
- Two RGW instances are spread across different storage nodes. They explicitly
  use pod networking even though the CephCluster uses host networking.

There are currently three OSD hosts (Eva 1–3). A host-level 4+2 pool cannot be
placed on this topology. Adding Eva 4 alone would still not provide six OSD hosts.
The new pool's erasure-code profile is selected at creation; changing shard counts
later requires a separately planned pool/data migration.

Deletion protection has several layers: the ObjectBucketClaim uses a StorageClass
with `reclaimPolicy: Retain`; CephObjectStore has `preservePoolsOnDelete: true`;
Argo `Prune=false,Delete=false` annotations protect the store, claim, class and
workstation user. These protections do not make objects immutable: authorized
Restic maintenance can delete objects within its own repository. No bucket-wide
expiration lifecycle or Object Lock retention is configured, since Restic must
remove locks and prune data deliberately.

The private `haproxy-restricted` ingress accepts LAN/private/VPN source ranges,
redirects HTTP to HTTPS, and obtains a trusted certificate from
`letsencrypt-prod`. DNS already points the hostname to the HAProxy LAN VIP
`192.168.1.230`. It does not use browser forward authentication or rewrite S3
paths, which would interfere with signed S3 requests. TLS terminates at HAProxy;
the backend RGW ClusterIP uses HTTP inside the cluster. Rook's generated endpoint
remains the internal service URL for provisioning; external clients explicitly use
the HTTPS URL above. Rook 1.21.2's OBC provisioning client discards the TLS flag of
an advertised endpoint behind an ingress, so advertising HTTPS:443 while the
actual gateway uses HTTP causes HTTP requests to port 443 and is intentionally
avoided here.

## Identities and repository separation

| Device/use | Repository prefix | RGW identity |
| --- | --- | --- |
| This workstation (Arch now, NixOS later) | `restic/nixos-desktop/` | `backup-nixos-desktop` |
| Kaylee iPhone Finder backups on macOS | `restic/iphone-kaylee/` | `backup-iphone-kaylee` |
| Other household phones | Reserve distinct prefixes per device | Add identities when selecting a supported backup client |
| Wife's laptop | Reserve its own prefix | Add a separate identity and Restic password |
| OPNsense | Reserve a config-export prefix/repository | Add a separate identity for encrypted configuration exports |

For the workstation, Rook generates
`rook-ceph/rook-ceph-object-user-backups-backup-nixos-desktop`. Its keys are
`AccessKey` and `SecretKey`. The Ceph user has no administrative capabilities,
and `maxBuckets: -1` disables new bucket creation (zero would mean unlimited).
Its read/write/delete operation mask is still constrained by the bucket policy.

The policy permits location lookup for `backups`, listing only
`restic/nixos-desktop` and descendants, and object/multipart operations only below
`restic/nixos-desktop/`. It does not allow listing the bucket root, accessing
other device prefixes, changing the policy, or deleting the bucket itself.

The ObjectBucketClaim also produces a Secret named `backups`. Those are bucket
owner credentials, reserved for administration/recovery. Do not distribute them
to ordinary devices. Credential values never belong in this repository, issue
comments, shell history, or command-line arguments. Preserve device credentials
and repository passwords in independent recovery material; Kubernetes Secrets
alone are not an independently recoverable credential store.

Use path-style S3 addressing and region `us-east-1` for this deployment. The
workstation Restic repository URL is:

```text
s3:https://s3.rcrumana.xyz/backups/restic/nixos-desktop
```

Adding another device requires a new CephObjectStoreUser and policy statements
for that device's unique prefix, submitted through GitOps. Rook supports policy
updates on an already-bound OBC; there is no need to replace the bucket or claim.
Each device should use a separate Restic encryption password. Retention is applied
per repository by its backup client, never through a bucket-wide expiration rule.

## Verification and recovery

Before accepting a migration backup, verify live state rather than only rendered
manifests:

```sh
kubectl -n rook-ceph get cephobjectstore backups
kubectl -n rook-ceph get cephobjectstoreuser backup-nixos-desktop
kubectl -n rook-ceph get objectbucketclaim backups
kubectl get objectbucket
kubectl -n rook-ceph get pods -l app=rook-ceph-rgw
kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph health detail
kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph osd pool ls detail
kubectl -n rook-ceph get certificate s3-rcrumana-xyz-tls
```

Confirm the bucket is private and resides on the new EC data pool; confirm the
workstation key cannot list the root or access another prefix. Use the
workstation's independently stored password and key for `restic snapshots`,
`restic check --read-data`, and a restore of a specific snapshot to scratch space.
Compare restored contents, metadata and symlinks with the source. Repeat recovery
from the custom installer before repartitioning either workstation disk.

On loss of the workstation, the repository must be accessible without the old
machine's runtime secrets. On loss of the cluster, GitOps reconstructs the control
plane configuration but does not reconstruct lost backup objects. Keep an
independent additional copy of irreplaceable files. Do not delete/recreate the
OBC to fix an access problem: inspect the retained bucket, generated owner
identity and current policy first.

Validation performed before rollout: both Kustomize roots rendered successfully,
all five new Kubernetes resources passed server-side dry runs against the
installed CRDs, and an independent review checked the EC topology, retention,
networking and prefix policy.

Initial live rollout on 2026-11-08 verified the store Ready and the permanent
bucket claim Bound. The bucket uses `default-placement`, whose STANDARD data
pool is `backups.rgw.buckets.data`; live pool properties show EC 2+1,
`stripe_width 32768` (two 16 KiB data chunks), EC optimizations, and host failure
domains. The workstation user reports `max_buckets: -1`, operation mask
`read, write, delete`, and no admin capabilities. Ceph remained `HEALTH_OK`.
The TLS-advertised endpoint issue above was corrected through GitOps before the
bucket could be provisioned; startup HTTP 503 errors disappeared after RGW
readiness. The workstation migration/backup report records actual positive and
negative S3 access checks, backup/restore snapshot IDs, and results separately.

For direct RGW administration from the toolbox, select this store explicitly:
`radosgw-admin --rgw-realm backups --rgw-zone backups ...`. The toolbox's default
realm may differ. Be careful with `user info` and `zone get`: their full JSON
contains credentials; never paste those outputs into tickets or chat logs.

References:
[Rook object store](https://rook.io/docs/rook/latest-release/CRDs/Object-Storage/ceph-object-store-crd/),
[OBC policy and retention](https://rook.io/docs/rook/latest-release/Storage-Configuration/Object-Storage-RGW/ceph-object-bucket-claim/),
[Ceph max-buckets semantics](https://docs.ceph.com/en/tentacle/man/8/radosgw-admin/#cmdoption-max-buckets),
[pinned Rook bound-policy update test](https://github.com/rook/rook/blob/v1.21.2/tests/integration/object/bucket/policy/policy.go).

## Kaylee iPhone backup enrollment

The macOS Finder/MobileSync backup dataset uses an independent encrypted Restic
repository at `s3:https://s3.rcrumana.xyz/backups/restic/iphone-kaylee`.
The Rook-generated Secret is
`rook-ceph/rook-ceph-object-user-backups-backup-iphone-kaylee` (`AccessKey`,
`SecretKey`). The client must use path-style S3 addressing and `us-east-1`.
Its policy grants only repository-scoped object operations and listing, with no
bucket creation or administrative capabilities. The desktop statements remain
unchanged.

Client credentials belong in the macOS login Keychain and a recovery record at
Vault `kv/backups/devices/iphone-kaylee/s3` for the RGW keys and
`kv/backups/devices/iphone-kaylee/restic` for the independent repository password.
The existing External Secrets controller seeds the password with `IfNotExists`,
reads that durable value back into a client Secret, and preserves the RGW
recovery keys without deleting Vault data. Reconciliation does not rotate the
repository password. No Vault root token is required for client enrollment.
Never commit credential values or recovery passwords. Preserve completed archived
Finder backups and record unfinished/empty folders separately; uploading an
unfinished folder does not make it a restorable Apple backup. Keep local originals
until full repository verification and a content/metadata restore comparison pass.
