# Recovery

Recover access and data from independent material before relying on services that
the cluster hosts itself. The administration PC is `192.168.1.10`; its kubectl,
SSH access and private recovery sets must remain usable without Gitea, Vaultwarden
or the cluster VIP. Source reconstructs configuration, not lost application data.

## Recovery material

Private recovery sets are under `~/cluster-migration-state/` on the PC. They
include etcd and Vault snapshots, credentials and selected application exports.
Choose a verified, compatible recovery point rather than assuming a historical
filename is current. Keep copies protected and outside Git; refresh data snapshots
as data changes. [Storage and backups](storage-backups.md) distinguishes device
backups and same-cluster snapshots from an independent cluster disaster backup.

The PC's mode-0600 `~/vault-init.json` contains Vault unseal shares and a privileged
root token. The hardening recovery set `~/cluster-migration-state/hardening-20261111/`
contains the independently retained age identity and API encryption-key copy.
Do not print, upload or put these values in shell arguments. Keep old encryption
keys for snapshots encrypted with them. An etcd snapshot containing Secretbox
records requires the corresponding provider keys as well as the snapshot.

The external backup destination and its automation remain unfinished. Existing
manual/offline copies and local restore tests do not establish current offsite
coverage. Do not remove recovery sets as part of scratch cleanup.

## Restore the foundation first

1. Restore host networking, DNS, API and etcd quorum using the matched node source
   and selected recovery point. Use `k8s-api.lab.home` for API TLS validation.
2. Recover Cilium/CNI, Ceph and volume access, then Vault pods and unsealing.
3. Verify Vault authentication and External Secrets before starting consumers.
4. Recover PostgreSQL and dependent filesystem/object data from compatible points.
   Restore Gitea/Harbor access before depending on GitOps and private artifacts to
   reconstruct the remaining applications; see [delivery](delivery.md).
5. Verify actual application access, data and restore behavior before resuming
   automation or further maintenance.

Do not run kubeadm reset, initialize an existing Vault cluster, remove Raft peers,
delete PVCs or reformat Ceph disks for an ordinary reboot or unseal problem. A
snapshot restore is a planned data recovery operation. Preserve existing state and
take a current verified snapshot when possible before choosing that operation.

## Vault unsealing

Vault uses three integrated-Raft voters in `security/vault-app-replicated` and a
Shamir seal. A healthy leader does not unseal a restarted follower automatically.
Eva 1–3 instead run `vault-auto-unseal.timer`, using their local API and separately
TPM/systemd-bound credentials. A bounded Kubernetes Lease serializes attempts.
Eva 4 has no unseal credential.

After API, networking and storage recover, let those timers run. Read-only checks:

```sh
kubectl -n security get pods -l app.kubernetes.io/name=vault -o wide
kubectl -n security exec vault-app-replicated-0 -- vault status
kubectl -n security exec vault-app-replicated-1 -- vault status
kubectl -n security exec vault-app-replicated-2 -- vault status
kubectl get clustersecretstore vault
```

Require all three replicas unsealed, one active leader, three Raft voters and a
Ready SecretStore before another disruption. Inspect the host timer and its journal
if automatic recovery fails. TPM resets, Secure Boot/firmware policy changes or
loss of the systemd host key can require reprovisioning its credential.

Vault uses `OnDelete`: a reconciled image or Pod-template change does not restart
existing peers. Plan PDB-respecting replacements one peer at a time, starting with
standbys, and verify the full quorum above between replacements. Preserve data
claims and Raft membership throughout maintenance.

The independent PC provides the manual fallback:

```sh
python3 ~/Dev/github/cluster-node/scripts/vault-recovery.py status
python3 ~/Dev/github/cluster-node/scripts/vault-recovery.py unseal
```

The helper sends shares from the local bundle over stdin and refuses unexpected
seal/uninitialized states. It does not initialize, rejoin or restart Vault.
Rekeying requires replacing all three host credentials. The authoritative host
procedure is the [node recovery guide](https://git.rcrumana.xyz/rcrumana/cluster-node/src/branch/master/docs/recovery.md).

For a new Raft snapshot, discover the active leader first and verify the resulting
archive/checksum. A standby redirect can produce an incomplete download. Keep
the unseal material and data snapshot: neither replaces the other. Never persist
a root-token login inside a Vault container or downgrade its binary across a
storage-format upgrade as a recovery shortcut.

## API encryption and audit recovery

Secretbox provider configuration and metadata audit policy are supplied by the
NixOS hardening module. All API servers must be able to decrypt a new key before
any starts writing with it. Restore the matched key/provider on every API server
when restoring encrypted state. Do not disable the module or remove an old key
while live records or retained snapshots require it.

Follow the [node hardening guide](https://git.rcrumana.xyz/rcrumana/cluster-node/src/branch/master/docs/control-plane-hardening.md)
for deployment, rotation and a deliberate return to plaintext. Bootstrap and
managed kubeadm source retain the necessary mounts/flags. Audit policy must be
materialized as a file available inside the API container; a host symlink alone
does not prove its target is mounted there.

## Emergency household export

On the administration PC, make sure `/NAS` is mounted, writable and has enough
space. Open a terminal and run:

```sh
cd /home/rcrumana/Dev/github/k8s-cluster
sudo ./scripts/emergency-cluster-dump.sh
```

Leave the terminal open until it reports completion. The script stages an export
and publishes `/NAS/dump`, retaining the previous dump under a backup name. It
exports configured cluster secrets and household application data; Vaultwarden
exports require the locally configured account list and usable account access.
Its local configuration is `/etc/emergency-cluster-dump.conf`; the repository
[example](../scripts/emergency-cluster-dump.conf.example) contains no credentials.

Read `/NAS/dump/README-FIRST.txt` and `/NAS/dump/connect-device.md`. A completion
with warnings can still contain useful data: inspect `last-success.json`,
`_infra/app-status.tsv` and `_infra/failures/` for missing exports. An interrupted
run may leave `/NAS/.dump-staging-*`; preserve it for inspection. Treat readable
secret exports as private recovery material. An emergency export is not proof
that every application has a current, consistent backup.

## Restore a household iPhone backup

On the enrolled Mac, the maintained client reads its scoped RGW and Restic
credentials from Keychain item `household-backups:iphone-kaylee`. Find and fetch a
snapshot into a new or empty directory:

```sh
~/bin/backup-iphone-kaylee snapshots
~/bin/backup-iphone-kaylee fetch latest "$HOME/Downloads/Kaylee-Phone-Restore"
```

Use a snapshot ID instead of `latest` to select a recovery point. `fetch` verifies
the restored contents. To place it directly in Finder's **empty** backup folder:

```sh
~/bin/backup-iphone-kaylee fetch latest \
  "$HOME/Library/Application Support/MobileSync/Backup"
```

Fetching into Finder pauses automatic archiving so the phone restore can finish.
Manual controls are `~/bin/backup-iphone-kaylee pause` and `resume`; resume only
after the phone restore. Preserve the separate Finder encryption password: the
Restic password cannot decrypt the Apple backup. The background launcher needs
Full Disk Access for `~/Applications/Kaylee Backup.app`.

The worker verifies a full restore and independent inventory before deleting local
archived copies; failed jobs retain their pending data under
`~/Library/Application Support/HouseholdBackups/iphone-kaylee/jobs/`. Preserve those
jobs during troubleshooting. Storage, credential recovery paths and repository
isolation are in [storage and backups](storage-backups.md).
