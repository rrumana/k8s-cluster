# Media

Application definitions are under [cluster/apps/media](../cluster/apps/media).
ARR prefers Eva 4 to reduce I/O and network contention on the three etcd
hosts during bulk seeding. All four Eva storage nodes remain eligible. If ARR
starts on another Eva during an outage, it stays there until the Pod is rescheduled.
Jellyfin's server and distributed FFmpeg workers, and Immich's server and CPU
machine-learning service, run in the Eva pool. These singleton deployments use `Recreate`;
updates can interrupt playback, downloads or photo processing.

## Requests, downloads and playback

Solid arrows show traffic or control; dotted arrows show application setup
contracts. Seerr-to-Servarr, indexer and download-client settings live in
application state rather than these manifests, so confirm them in the apps.
The repository does not declare a fixed Seerr-to-Jellyfin/Plex integration;
playback routes below are independent client routes.

```mermaid
flowchart LR
    Client["Browser / playback client"] --> Edge["HAProxy HTTPS"]
    subgraph ARR["One arr-stack Pod / prefers Eva 4 / shared network namespace"]
        Seerr["Seerr / Jellyseerr"]
        Servarr["Sonarr / Radarr"]
        Lidarr["Lidarr"]
        Prowlarr["Prowlarr"]
        Qbit["qBittorrent"]
        PF["pf-sync"]
        VPN["Gluetun / tun0 / kill switch"]
        Seerr -.->|"request API setup"| Servarr
        Prowlarr -.->|"indexer API setup"| Servarr
        Prowlarr -.->|"indexer API setup"| Lidarr
        Servarr -.->|"download-client API setup"| Qbit
        Lidarr -.->|"download-client API setup"| Qbit
        PF -->|"localhost API: port and adapter"| Qbit
        Qbit <-->|"peer payload"| VPN
    end
    Edge -->|"jellyseerr service"| Seerr
    Edge -->|"jellyfin service"| Jellyfin["Jellyfin / Eva server"]
    Edge -->|"plex service"| Plex["Plex / Eva"]
    VPN <-->|"WireGuard"| Proton["Proton VPN"]
    Proton <-->|"torrent traffic"| Peers["Trackers / peers"]
```

[ARR's deployment](../cluster/apps/media/arr/deployment.yaml) and
[Services](../cluster/apps/media/arr/service.yaml) establish the shared Pod,
listeners and VPN controls. Gluetun supplies the forwarded-port file to pf-sync
through an `emptyDir`; pf-sync verifies the listener as well as setting API
preferences. Cluster API/database access uses allowed cluster subnets rather
than the torrent payload route. Administrative UI routes are omitted for
readability. Seerr's PostgreSQL target is separately declared in
[arr-postgres-config](../cluster/apps/media/arr/postgres-configmap.yaml).

Mobile API clients use `https://sonarr.rcrumana.xyz`,
`https://radarr.rcrumana.xyz` or `https://lidarr.rcrumana.xyz` with the respective
application's API key from **Settings → General → Security**. Only `/api` and its
subpaths bypass Authentik; Sonarr/Radarr use `/api/v3` and Lidarr uses `/api/v1`.
Supply the key using `X-Api-Key` or the client's API-key field. These routes are
public HTTPS endpoints and do not require Headscale, including on mobile. Browser
interfaces retain their owner-only Authentik login. See [security and access](security-access.md).

## Shared library and paths

`media-library-bulk` retains the 7-TiB library on the `cephfs` filesystem's
EC 2+1 bulk pool. `media-library-bulk-torrent` is a static CSI alias to the
**same existing subvolume**, with separate mount options. Eva-specific aliases
are retained but do not pin the current ARR deployment. Their `rootPath` values
identify the data; do not replace them with a guessed path or provision a new
empty claim when moving a workload.

ARR mounts the library at `/media`. Its `/temp` is the same CephFS volume's
`Torrent/.incomplete` directory, not `/var/lib/qbit-temp` on Eva 3. Incomplete
and completed files therefore remain on the same filesystem for moves and
hardlinks. Jellyfin maps `Torrent/{Shows,Movies,Music}` to `/tv`, `/movies` and
`/music`. The LAN NFS export `/media` exposes the retained library subvolume;
include external NFS clients when fencing writes for a restore or migration.

The torrent aliases set `rasize=32768`: one 32-KiB EC stripe, reducing sparse
read amplification. Old 128-KiB readahead and local-replica instructions are
obsolete. EC shards do not provide complete host-local replicas, so
`read_from_replica`/`crush_location` are not substitutes for this policy.

Thick arrows below mean file/volume I/O, not HTTP or torrent traffic. The two
library claims are aliases to one subvolume; config claims are separate per
application. Playback mounts come from the
[Jellyfin](../cluster/apps/media/jellyfin/deployment.yaml) and
[Plex](../cluster/apps/media/plex/deployment.yaml) deployments.

```mermaid
flowchart LR
    ARR["arr-stack / prefers Eva 4"] ==>|"qbit /temp: Torrent/.incomplete"| Library[("Shared CephFS media subvolume")]
    ARR ==>|"qbit and Servarr /media: imports and hardlinks"| Library
    Jellyfin["Jellyfin / Eva server"] ==>|"/tv /movies /music: library reads"| Library
    Plex["Plex / Eva"] ==>|"/tv /movies /music: library reads"| Library
    ARR ==>|"app config; Seerr /app/config"| Config[("Separate config PVCs / one per app")]
    Jellyfin ==>|"/config"| Config
    Plex ==>|"/config"| Config
    Jellyfin ==>|"/cache/transcodes"| Scratch[("Shared CephFS cache / disposable")]
```

## ARR VPN and qBittorrent

Nine containers share Gluetun's network namespace and kill switch. Changing
any container image recreates the whole Pod and reconnects the VPN. WireGuard
credentials come from Vault `kv/apps/media/gluetun-env`; private keys and
downloaded profiles must stay outside Git. The selected Proton pool requires
P2P/NAT-PMP forwarding. When changing credentials, update the deployment's
credentials revision as well as the Vault value; those counters are independent.

`pf-sync` tests fresh external HTTPS connectivity, reconciles the forwarded
port and binds qBittorrent to `tun0`. On adapter changes it first confirms a
loopback reset, then verifies the actual tunnel listener. Do not switch to
`Any interface` to repair connectivity. A fresh VPN health result, current
forwarded port and listening socket are separate checks. UI Services publish
unready addresses deliberately so administration remains reachable during VPN
failure; their ingress authentication and NetworkPolicies still apply.

Normal tracker fallback stays enabled: announcing to every tracker/tier can
amplify reconnect traffic. Current numeric connection limits are declared in
the deployment. `QB_RECONCILE_PERFORMANCE=false` leaves thread/cache settings
under persisted client control rather than forcing the example defaults on
every start. Verify actual preferences before attributing performance to an
environment variable. Native reconnection/forwarding may take several minutes;
inspect the Gluetun and pf-sync state before restarting the entire stack.

## Eva media compute

The [Jellyfin server](../cluster/apps/media/jellyfin/deployment.yaml) remains a
single database writer on its original RBD claim. It delegates FFmpeg and
FFprobe over SSH to the four Eva workers. Its public URL and Authentik identity
remain unchanged. The identity bootstrap uses the supported MediaBrowser
authorization header. Live cutover checks preserved the server identity, all
six user IDs and every library count, confirmed the public web UI and enabled
Authentik provider, and transcoded an existing 4K HDR title through an Eva
worker into valid 1080p H.264/BT.709 HLS segments.

Immich ML uses the matching upstream CPU image in the Eva pool, with no hostname
pin or preference. Its current large model choices remain
`ViT-L-14-336__openai`, `antelopev2` and `PP-OCRv5_server` at OCR resolution 1080.
The original GPU cache remains on the existing PVC; CPU artifacts live under
`/cache/amd64-cpu`. CPU load and prediction tests cover all three pipelines,
including a server-to-ML request through the live Service. Such probes establish
execution and format compatibility; photo search/recognition quality still needs
representative user evaluation. The ARM64 CUDA alternative is built from
[Dockerfile.immich](../scripts/media/spark/Dockerfile.immich). The 3.4.2 build
using uv 0.13.9 is published as
`harbor.rcrumana.xyz/apps-private/immich-machine-learning:v3.4.2-cuda13.0.3-ort1.30.0-uv0.13.9@sha256:0782ace08fdbe32532695c003e259fc9c9daffa38f2c74c122d549011aad3810`.
It completed antelopev2 face detection on a GB10 with CUDA. Available unified
memory varies with the model server on each Spark.

The Evas' Radeon 610M devices expose H.264 encoding and HEVC Main10 decoding.
The working native Jellyfin path uses VA-API decode/encode with CPU scaling and
BT.2390 SIMD tone mapping. The tested VA-API/Vulkan zero-copy path failed frame
import; the worker capability response excludes Vulkan and OpenCL so Jellyfin
chooses its working copy-back path. Original FFmpeg binaries remain unchanged.

Native API/HLS tests exercised eight simultaneous synthetic 94-Mbps 4K24 Main10
HDR-to-1080p H.264 sessions, two per Eva, at 28–34 fps per job. Downloaded
segments were inspected as H.264 1920×1080 with BT.709 output metadata. Seeking
requested a later HLS segment and generated FFmpeg's `-ss 21` path; subtitle
burn-in and trickplay generation also passed. Separate eight-stream probes
using a representative 4K HDR10 clip sustained about 42–43 fps. The earlier
process-level probe overlapped eight transcodes with repeated live Immich
CLIP/face/OCR requests; all predictions succeeded and video remained above
24 fps. These are short-clip capacity and compatibility checks, not a
movie-length soak or a comprehensive picture-quality comparison.

The [worker StatefulSet](../cluster/apps/media/jellyfin/ffmpeg-workers.yaml) uses
required host anti-affinity and one render-device allocation per replica,
placing one worker on every Eva. The generic device plugin exposes only
`/dev/dri/renderD128`. SSH and FFmpeg run as UID 1000 without privileged
containers; a small root init protects their private temporary directory.

```mermaid
flowchart LR
    Client["Playback client"] --> Server["One Jellyfin server / Eva"]
    Server --> DB[("Original RBD / sole database writer")]
    Server --> Wrapper["rffmpeg / local dispatch state"]
    Wrapper -->|"SSH commands and stdin control"| Workers["FFmpeg worker pool / all four Evas"]
    Server ==> Cache[("Shared CephFS cache, metadata and segments")]
    Workers ==> Cache
    Workers ==>|"read only"| Media[("Existing CephFS media library")]
```

The [pinned image build](../scripts/media/eva/image.nix) combines the existing
AMD64 Jellyfin image, Python, OpenSSH and
[rffmpeg](https://github.com/joshuaboniface/rffmpeg). The maintained rffmpeg
patch verifies host identities, atomically reserves jobs, admits two
input-processing FFmpeg jobs per worker, queues excess work and reclaims dead
reservations. Direct-play viewers do not reserve an encoder slot. One local
SQLite database records dispatch state; it is separate from Jellyfin's
application database and rebuilt at server startup.

SSH runs a forced FFmpeg/FFprobe command. `exec` removes the intermediate shell;
parent-death signals and bounded termination prevent abandoned encoders.
Embedded font extraction carries Jellyfin's working directory in a quoted,
versioned request. The worker accepts it only beneath the shared attachments
tree, rejects traversal and symlink escapes, and launches FFmpeg there without
evaluating a shell. This preserves relative `-dump_attachment` filenames; an SSH
session's default directory is read-only. Keep workers on the new image before
updating the server that sends these requests; their earlier Argo wave enforces
that order. Regression checks cover quoting, empty attachment filenames, path
validation and extraction through the real wrapper on all four workers.
Cancellation and forcibly killed-wrapper tests checked the actual worker
processes as well as dispatch state. Native `p`, `u` and `q` commands preserve
pause/resume throttling and graceful stop. An injected worker restart failed
its active job, a fresh request succeeded on another worker, and the worker
returned healthy. Active jobs are not transparently migrated between hosts.

The image also carries a narrow
[marker-creation compatibility fix](../scripts/media/eva/marker-fix/Program.cs).
Jellyfin's check-then-create sentinel used an exclusive file handle and could
fail simultaneous initial HLS requests on CephFS. The build changes only that
marker call to shared `OpenOrCreate`; database locking and other file creation
are unchanged. An exact original-assembly hash guards application of the fix.
The missing-marker/eight-client regression test passed. Review this patch and
rebuild the image when updating the pinned base.

External Secrets generates separate client and pool-host Ed25519 identities
with `CreatedOnce`. Workers receive the client's public key, their host private
key, read-only media and shared FFmpeg paths. They have no client private key,
Kubernetes API token or application database mount.

`jellyfin-shared-cache` is a separate 64-GiB CephFS RWX claim. The server and
workers share identical cache, transcode, `TMPDIR`, subtitle, attachment,
trickplay and metadata paths. The
[migration initializer](../cluster/apps/media/jellyfin/configure-transcoding.py)
copies existing trees while the server is stopped, preserves the original RBD
trees and `encoding.xml.pre-eva`, and marks the import complete only after all
copies succeed. Later starts preserve the shared copies. The existing database
stays on its original exclusive claim.

Jellyfin sets `DOTNET_USE_POLLING_FILE_WATCHER=1` for .NET configuration-file
providers. Their default recursive `/config` watchers otherwise include the
shared metadata mount and pin thousands of CephFS directory capabilities even
while idle, causing `MDS_CLIENT_RECALL`. Polling retains configuration reloads;
Jellyfin's separate native media-library watchers remain enabled. Preserve this
setting in the production server and any isolated qualification environment.
Verify watcher counts, client capability release and MDS health when changing
these mounts or upgrading the runtime; increasing MDS cache memory does not
release watched inodes.

Transport and migration regression tests live under
[scripts/media/eva](../scripts/media/eva). Live qualification needs disposable
storage and separate workers, or an explicit maintenance cutover. A second
Jellyfin server must not share the production cache: its cleanup tasks and
capacity accounting would conflict. Generated samples, reports and credentials
belong outside Git; remove disposable media after qualification.

## Immich photo processing

[Immich's configuration](../cluster/apps/media/immich/configmap.yaml) declares
its PostgreSQL, Valkey and ML endpoints. Its job queues use DB 2 on the shared Valkey primary. Photo
storage and the ML model cache are separate RBD claims, distinct from the ARR
CephFS movie/music library. Solid arrows are requests; thick arrows are volume
I/O. The ML worker receives prediction inputs over its service, not a direct
mount of the photo library.

```mermaid
flowchart LR
    Client["Phone / browser"] -->|"HTTPS upload and API"| Edge["HAProxy / immich service"]
    Edge --> Server["Immich server / Eva pool"]
    Server -->|"SQL :5432"| PG["pg-media-rw / PostgreSQL + VectorChord"]
    Server -->|"Redis protocol :6379"| Queue["valkey-apps-primary / DB 2 job state"]
    Server -->|"prediction HTTP :3003"| ML["Immich ML / Eva pool / CPU"]
    Server ==>|"/usr/src/app/upload"| Photos[("immich-photos-critical / photo-library PVC")]
    ML ==>|"/cache"| Models[("immich-ml-cache-critical / model-cache PVC")]
```

## Recovery

Preserve existing PVC/PV identities, application login/SSO secrets and a matched
database/filesystem recovery set. Jellyfin rollback needs its old config data
alongside the old image. Immich needs PostgreSQL with the required VectorChord
extensions, photos and matching settings; a database archive alone does not
back up the photo library. ARR config/resume state and the media library are
also separate recovery requirements. Restore into isolated storage before
switching a production application to recovered data.

No complete, independently verified media recovery set is currently established.
Historical PC recovery directories are absent; in-cluster snapshots do not
provide an independent copy. Establish and test matched application/database
and media-library recovery sets before relying on rollback or disaster recovery;
see [storage-backups.md](storage-backups.md).
