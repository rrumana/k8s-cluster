# Recovery

The recovery chain is incomplete: there is no NAS or working emergency household
export. A portable export module for future NixOS devices is deferred to a later
session. Source reconstructs configuration, not lost application data.

The administration PC is `192.168.1.10`; its kubectl, SSH access and independently
held credentials must remain usable without Gitea, Vaultwarden or the cluster VIP.

## Recovery material

Historical archive paths do not establish an available recovery point. There is
no verified complete application/database export set currently documented. Before
a data restore, locate a compatible snapshot and verify it and the required keys.
[Storage and backups](storage-backups.md) distinguishes device backups and
same-cluster snapshots from an independent cluster disaster backup.

The PC's mode-0600 `~/vault-init.json` contains Vault unseal shares and a privileged
root token. The hardening recovery set `~/cluster-migration-state/hardening-20261111/`
contains the independently retained age identity and API encryption-key copy.
Do not print, upload or put these values in shell arguments. Keep old encryption
keys for snapshots encrypted with them. An etcd snapshot containing Secretbox
records requires the corresponding provider keys as well as the snapshot.

The independent backup destination and its automation remain unfinished, and
Renovate updates remain paused while that protection is missing. Retain existing
keys and any recoverable snapshots; their existence alone does not establish a
complete or current offsite backup.

## Restore the foundation first

The full independent backup/export prerequisite is currently incomplete. This
diagram shows the required order for a planned recovery once the selected scope's
data and keys have been located and verified.

```mermaid
flowchart TD
    ready{"Full-restore prerequisites verified?<br/>Compatible snapshots/exports<br/>and independent matching keys"}
    ready -->|"No: current complete-chain gap"| gap["Establish missing recovery material<br/>No NAS or working household export today"]
    ready -->|"Yes: for the planned scope"| foundation["Matched node source + host network/DNS<br/>API / etcd + Secretbox provider keys"]
    foundation --> storage["Cilium/CNI<br/>Ceph + volume access"]
    storage --> vault["Vault quorum + unseal<br/>Verified External Secrets access"]
    vault --> data["Matched PostgreSQL<br/>and filesystem/object data"]
    data --> delivery["Gitea + Harbor access"]
    delivery --> apps["GitOps consumers<br/>Verify restored data + application workflows"]
```

Each arrow means the next stage depends on the previous one. Use
`k8s-api.lab.home` for API TLS validation; [delivery](delivery.md) covers recovering
source and artifact access. Verify application behavior before resuming automation
or further maintenance. Cilium must work before cert-manager can supply Hubble's
steady-state certificates; see [bootstrap dependencies](architecture.md#bootstrap-and-external-dependencies).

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
python3 ~/Dev/github/nixos-machines/scripts/vault-recovery.py status
python3 ~/Dev/github/nixos-machines/scripts/vault-recovery.py unseal
```

The helper sends shares from the local bundle over stdin and refuses unexpected
seal/uninitialized states. It does not initialize, rejoin or restart Vault.
Rekeying requires replacing all three host credentials. The authoritative host
procedure is the [machine recovery guide](https://git.rcrumana.xyz/rcrumana/nixos-machines/src/branch/main/docs/recovery.md#vault-recovery).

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

Follow the [machine hardening procedure](https://git.rcrumana.xyz/rcrumana/nixos-machines/src/branch/main/docs/recovery.md#control-plane-hardening)
for deployment, rotation and a deliberate return to plaintext. Bootstrap and
managed kubeadm source retain the necessary mounts/flags. Audit policy must be
materialized as a file available inside the API container; a host symlink alone
does not prove its target is mounted there.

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
