# Kaylee's iPhone Finder backups

The client reads its repository password and scoped RGW key from the native macOS
Keychain item `household-backups:iphone-kaylee`. It does not put passwords in shell
arguments or credential files. Dependencies are Homebrew Python 3 and restic.

## Automatic archiving on the enrolled Mac

Create a Finder backup of Kaylee's existing phone normally. The per-user launch
agent `xyz.rcrumana.backup.iphone-kaylee` checks every ten minutes while logged
in. Per the household preference, it accepts every iPhone Finder backup on this
Mac, requires Finder's `finished` status and
the complete metadata files, and waits ten minutes without file changes.

The worker moves the completed backup into its private pending queue, uploads
it to Ceph, runs a repository check, downloads a full verification restore, and
compares every file against an independent SHA256 inventory. Only then does it
remove both local copies. A failed upload or comparison keeps the queued backup
for retry. Snapshots in Ceph are retained; no cloud retention/deletion job is
configured. Removing the local Finder backup means the next phone backup will
need to create a full local copy before it can be archived again.

macOS Full Disk Access must be enabled for `~/Applications/Kaylee Backup.app`.
The native launcher gives this background task its own privacy identity. It
starts the fixed Python worker and accepts only the optional `--status` argument.
The launch agent uses `caffeinate` to prevent idle sleep while working.

Private configuration, pending jobs, and receipts are under
`~/Library/Application Support/HouseholdBackups/iphone-kaylee/`. The configuration
uses `device_identifiers: null` for all iPhone backups; setting a list restricts
archiving to those phone identifiers. iPad backups are excluded. Failures appear in
`auto-archive.log`; pending data remains in `jobs/<job-id>/Backup/`.

```sh
~/bin/backup-iphone-kaylee pause
~/bin/backup-iphone-kaylee resume
```

Pausing takes effect before the next job; it does not interrupt a running upload.

## Retrieve a backup

```sh
~/bin/backup-iphone-kaylee snapshots
~/bin/backup-iphone-kaylee fetch latest "$HOME/Downloads/Kaylee-Phone-Restore"
```

`fetch` downloads the Finder backup directory from either an automatic or initial
snapshot and verifies the restored content. A specific snapshot ID may replace
`latest`. Automatic snapshots include a `phone-<identifier>` tag so multiple
phones can be distinguished in the snapshot list. The target must be new or empty. To put a backup directly back into
Finder's empty backup directory:

```sh
~/bin/backup-iphone-kaylee fetch latest \
  "$HOME/Library/Application Support/MobileSync/Backup"
```

Fetching into Finder automatically pauses archiving so it can finish restoring
the phone. Run `resume` once the phone restore is done. Keep the separate Finder
backup encryption password: it is required when restoring the phone.

## Manual operations

On the enrolled Mac, the installed copy is private to the Mac user:

```sh
~/bin/backup-iphone-kaylee snapshots
~/bin/backup-iphone-kaylee backup --host macos-iphone-kaylee --tag iphone-kaylee \
  "$HOME/Library/Application Support/MobileSync/Backup"
~/bin/backup-iphone-kaylee check
```

Finish a Finder backup before running an upload. This uploads the backups already
present on the Mac; it does not initiate a new backup from the phone. Keep the
Finder backup encryption password separately: restic cannot replace that password
when restoring to a phone.

For this Mac's Ethernet adapter (`en7`, currently `192.168.1.145`), place
`--wired-ip 192.168.1.145` before the restic command. The HTTPS relay binds packets
to `en7` with macOS `IP_BOUND_IF`, and TLS is verified end to end. Without that
option the client uses the ordinary network route. The IP address and adapter
must match the current Mac network configuration.

```sh
~/bin/backup-iphone-kaylee --wired-ip 192.168.1.145 backup \
  --host macos-iphone-kaylee --tag iphone-kaylee \
  "$HOME/Library/Application Support/MobileSync/Backup"
```

Use a new, empty target when restoring; this leaves the original Finder backup
untouched:

```sh
~/bin/backup-iphone-kaylee restore SNAPSHOT_ID --target /path/to/empty/restore --verify
```

The initial upload includes an independent SHA256 inventory and is tagged
`protected-initial`. It is followed by a full restore and comparison of file
hashes, sizes, permissions, ownership, timestamps, and directory membership.
Its original local data is removed only after that comparison passes.

The repository is `s3:https://s3.rcrumana.xyz/backups/restic/iphone-kaylee`.
Vault recovery paths are `kv/backups/devices/iphone-kaylee/s3` (properties
`AccessKey` and `SecretKey`) and `kv/backups/devices/iphone-kaylee/restic`
(property `password`). The GitOps controllers preserve these credentials.
See [household RGW backups](../../../docs/household-rgw-backups.md).
