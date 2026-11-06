# Vault operations and local recovery

Eva 1–3 run the control plane and each hold a TPM-bound automatic unseal
credential. Eva 4 remains a worker accepting general applications, without
control-plane components or an unseal credential. Balthasar, Casper and Melchior
have been retired; recovery must not depend on their disks or addresses.

Vault runs as `security/vault-app-replicated-0`, `-1` and `-2`, with three
integrated-Raft voters on retained Ceph PVCs. An active leader does not unseal
a restarted follower by itself. Host timers perform that recovery locally.
This automates Shamir unsealing without changing Vault's seal type.

## Automatic recovery

Each Eva control-plane host runs `vault-auto-unseal.timer` every 30–40 seconds.
The service uses its local API endpoint and existing administrator kubeconfig;
it can unseal every Vault replica without the PC, Internet, VIP, DNS, ESO or
Vault being available to retrieve credentials. A bounded Kubernetes Lease
serializes attempts and expires if the current custodian fails.

Each host's credential is encrypted with both its systemd host key and TPM2,
bound to PCR 7. It contains only the two threshold Shamir shares, not the
Vault root token. Decryption happens in systemd's protected credential mount.
Shares travel through encrypted kubectl exec stdin, never command arguments.
Running root on a custodian is trusted to unseal Vault. Firmware/Secure Boot
policy changes, TPM resets or losing the host key can require reprovisioning.

The authoritative implementation, provisioning requirements and trust model
are in the private [cluster-node recovery guide](https://git.rcrumana.xyz/rcrumana/cluster-node/src/branch/master/docs/recovery.md).
Each of the three hosts independently recovered a deliberately restarted
follower during the 2026-11-06 maintenance tests, with the other two host timers
stopped. This does not replace an independent full-cluster power recovery test.

On a control-plane host:

```sh
sudo systemctl status vault-auto-unseal.timer
sudo journalctl -u vault-auto-unseal.service --since '-10 minutes'
```

After a restart, restore API, CNI and Ceph access first. Allow the host timer to
recover the Vault pods. Verify all three replicas are unsealed before another
disruption. Do not initialize an existing Vault cluster or repeatedly join
existing Raft members as part of ordinary reboot recovery.

## Independent manual fallback

The personal PC at `192.168.1.10` holds `/home/rcrumana/vault-init.json`, mode
0600, independently of the cluster and its password manager. The bundle
contains both unseal shares and a privileged root token. Never print, commit
or upload it, and never pass its values in shell arguments or logs.

Run from that PC:

```sh
python3 ~/Dev/github/cluster-node/scripts/vault-recovery.py status
python3 ~/Dev/github/cluster-node/scripts/vault-recovery.py unseal
```

The helper uses stdin for shares and stops on uninitialized Vault or an
unexpected seal configuration. It does not initialize, rejoin, restart or
remove anything. If host credential decryption fails, use the independent
bundle and follow the private provisioning guide. Rekeying Vault requires
replacing all three host credentials.

The verified data snapshot is
`~/cluster-migration-state/final-recovery/vault-raft.snap` on the PC (0600),
with checksum/inspection audit files alongside it. A snapshot and the unseal
bundle serve different purposes; retain both and refresh snapshots as data
changes. An additional encrypted offline copy remains a separate recovery task.

The November 6 maintenance rehearsal restored a production snapshot into an
isolated, temporary single-node Vault, unlocked it with the original shares,
and upgraded it from 1.16.2 through 1.21.4 to 2.2.1. Selected secret and policy
hashes remained unchanged; the isolated namespace and volume were removed.
The live cluster then followed the same version sequence, replacing followers
before the leader through PDB-respecting evictions. All three members
automatically unsealed, retained their PVCs and cluster ID, and passed actual
Kubernetes service-account authentication and an External Secrets refresh.
Private audits and additional snapshots are under `~/cluster-migration-state/`
on the personal PC.

Always discover the current active leader before saving a Raft snapshot; do
not assume ordinal 0 is active. A CLI request to a standby can produce an
incomplete snapshot because of redirect handling. Verify the snapshot archive
and checksums before treating a backup as usable. In Vault 2.x, rekey and
generate-root endpoints also require authentication; ordinary unseal still
uses the original share threshold. Do not substitute those operations for an
unseal or attempt a binary downgrade after a storage-format upgrade.

## Health and secret synchronization

```sh
kubectl -n security get pods -l app.kubernetes.io/name=vault -o wide
for p in vault-app-replicated-0 vault-app-replicated-1 vault-app-replicated-2; do
  kubectl -n security exec "$p" -- vault status
 done
kubectl get clustersecretstore vault \
  -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.message}{"\n"}{end}'
```

Require three unsealed replicas, one active leader, three Raft voters and a
Ready ClusterSecretStore. Authenticated Raft inspection should use a temporary,
least-privileged token passed over stdin; never persist a root login inside a
Vault container. Use actual Raft server IDs when diagnosing membership.

To refresh one ExternalSecret, annotate it without deleting the existing
application Secret (replace the example names):

```sh
kubectl -n web annotate externalsecret harbor-pull-creds \
  force-sync="$(date +%s)" --overwrite
kubectl -n web get externalsecret harbor-pull-creds
```

For a failed follower, preserve its PVC and inspect logs, seal state, peer
membership and storage health before choosing a recovery procedure. Removing
Raft peers, deleting PVCs and restoring snapshots are data recovery operations;
they are not ordinary unseal steps. Take and verify a current snapshot before
any such operation. Maintain at least two healthy voters while replacing a
member, and verify the active leader after every disruption.
