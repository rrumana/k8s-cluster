# Kaylee's iPhone Finder backups

The client reads its repository password and scoped RGW key from the native macOS
Keychain item `household-backups:iphone-kaylee`. It does not put passwords in shell
arguments or credential files. Dependencies are Homebrew Python 3 and restic.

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
There is no automatic deletion or retention job.

The repository is `s3:https://s3.rcrumana.xyz/backups/restic/iphone-kaylee`.
Vault recovery paths are `kv/backups/devices/iphone-kaylee/s3` (properties
`AccessKey` and `SecretKey`) and `kv/backups/devices/iphone-kaylee/restic`
(property `password`). The GitOps controllers preserve these credentials.
See [household RGW backups](../../../docs/household-rgw-backups.md).
