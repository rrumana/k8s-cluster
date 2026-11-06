# Jellyfin on Spark 1

Jellyfin 12.4.0 uses the standard LinuxServer `12.4ubu2604-ls58` image, pinned
by digest for both init containers and the server. The server remains a single
instance with a Recreate strategy, its original config PVC, and the shared media
library. Updates can briefly interrupt playback.

The SSO plugin remains 4.0.0.4. Jellyfin 12 disables deprecated authentication
headers, so both bootstrap containers use `Authorization: MediaBrowser Token=...`.
The installed Sonarr, Radarr and Seerr releases already use the supported header;
Seerr also uses POST for Quick Connect initiation. Homepage uses its version 2
widget. Older clients using deprecated authentication or `/emby` routes need
compatible client updates. Legacy authorization was not re-enabled.

The image's native ARM64 FFmpeg passed unprivileged H.264 NVENC encoding and
CUDA decoding/scaling followed by HEVC NVENC encoding on Spark 1, without CPU
fallback. The live encoding settings still select NVENC and disk-backed
`/cache/transcodes`. CPU and GPU memory limits remain unchanged.

## Upgrade verification

An independent full config archive was restored into empty storage before the
real 12.4 migration. The test mounted the media library read-only and denied
outbound traffic. Production then received its own fresh stopped-service backup
and filesystem snapshot before the new image started.

Both the rehearsal and production checks retained all six account identities,
password fingerprints, roles, four library IDs, and 10,678 watch-state rows.
The vendor migration reconciled two stale records for one item/user combination
to the latest watch state; comparison against that exact migration passed.
The 12,057 persisted media/metadata IDs and types remained unchanged, with one
derived user view regenerated. Total item count stayed 12,058.

SSO configuration and canonical account links, identity Secret UID and contents,
server identity, and the original PVC/PV were preserved. The identity hook
completed with no additional policy changes. LAN and the existing Cloudflare
Tunnel route returned the live version over verified HTTPS. The tunnel check
used the previously verified Cloudflare edge; public DNS deliberately follows
`direct.rcrumana.xyz`, and its separate direct-WAN path was not verified from
outside the LAN. The HTTPS OIDC authorization redirect passed; an interactive
user sign-in was not performed. A normal library scan was requested after
migration, without force-refreshing metadata.

## Recovery copies

Private evidence is on the administration PC in
`~/cluster-migration-state/jellyfin124-20261106/`:

- `before-124-config.tar.gz`: 9,936,974,616 bytes; full readback of all 43,131
  entries passed. It includes artwork, attachments and trickplay previews.
- `final-before-production-mutable-settings.tar.gz`: 93,751,717 bytes; a fresh
  stopped-service database/settings overlay, including native SQLite integrity
  verification. Restore it over the full archive for the latest independently
  backed-up account and application state. Generated artwork, attachments and
  trickplay caches are retained in the full archive, rather than recopied in
  this overlay; newly generated derivatives can be rebuilt from media.
- Verification JSON files contain SHA-256 checksums and the rehearsal/live
  database and API results.

`media/maintenance-jellyfin124-final-r3-1106` is the complete final filesystem
snapshot immediately before production migration. It remains on Ceph and is
not an independent backup. Earlier consistent snapshots are also retained.
The media files themselves are on the shared library PVC and are not backed up
by these config archives.

Reverting only the image does not undo database migrations. For rollback, stop
Jellyfin and coordinate the desired Git revision with restoration of the matched
old config data before starting the old image. Retain the PC copies until a
permanent independent backup destination exists.

References: [12.0 migration notes](https://github.com/jellyfin/jellyfin/releases/tag/v12.0),
[12.4 release](https://github.com/jellyfin/jellyfin/releases/tag/v12.4), and
[LinuxServer image](https://github.com/linuxserver/docker-jellyfin/releases/tag/12.4ubu2604-ls58).
