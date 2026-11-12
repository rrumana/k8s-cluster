# Media

Application definitions are under [cluster/apps/media](../cluster/apps/media).
ARR can schedule on any Eva storage-plane node; it is no longer pinned to Eva 3.
Jellyfin remains on Spark 1. Immich's server and CPU machine-learning service
run in the Eva pool. These singleton deployments use `Recreate`;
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
    subgraph ARR["One arr-stack Pod / any Eva / shared network namespace"]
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
    Edge -->|"jellyfin service"| Jellyfin["Jellyfin / Spark 1 / NVENC"]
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
Supply the key using `X-Api-Key` or the client's API-key field. These private
routes require LAN or Headscale access, including on mobile. Browser interfaces
retain their Authentik login. See [security and access](security-access.md).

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
    ARR["arr-stack / any Eva"] ==>|"qbit /temp: Torrent/.incomplete"| Library[("Shared CephFS media subvolume")]
    ARR ==>|"qbit and Servarr /media: imports and hardlinks"| Library
    Jellyfin["Jellyfin / Spark 1"] ==>|"/tv /movies /music: library reads"| Library
    Plex["Plex / Eva"] ==>|"/tv /movies /music: library reads"| Library
    ARR ==>|"app config; Seerr /app/config"| Config[("Separate config PVCs / one per app")]
    Jellyfin ==>|"/config"| Config
    Plex ==>|"/config"| Config
    Jellyfin ==>|"/cache/transcodes"| Scratch[("Pod disk emptyDir / disposable")]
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

## Spark acceleration and builds

Media workloads request time-sliced NVIDIA GPU claims. These share GB10 unified
memory with inference; a container RAM limit does not reserve GPU memory or
make simultaneous peak workloads safe. Check host memory and allocation
failures, including fragmentation, when CUDA fails despite apparent free RAM.

Jellyfin's pre-start configuration preserves the original encoding file and
enables NVENC with disk-backed `/cache/transcodes`. Validate a real unprivileged
NVDEC/CUDA/NVENC path after an image/driver change, rather than assuming a GPU
resource claim proves hardware transcoding. Its identity bootstrap uses the
supported MediaBrowser authorization header; do not re-enable deprecated client
authentication as an upgrade workaround.

Immich ML uses the matching upstream CPU image in the Eva pool, preferring Eva 4
without requiring that host. Its current large model choices remain
`ViT-L-14-336__openai`, `antelopev2` and `PP-OCRv5_server` at OCR resolution 1080.
The original GPU cache remains on the existing PVC; CPU artifacts live under
`/cache/amd64-cpu`. CPU load and prediction tests cover all three pipelines,
including a server-to-ML request through the live Service. Such probes establish
execution and format compatibility; photo search/recognition quality still needs
representative user evaluation. The historical ARM64 CUDA recipe remains in
[Dockerfile.immich](../scripts/media/spark/Dockerfile.immich) for rollback.

The Evas' Radeon 610M devices expose H.264 encoding and HEVC Main10 decoding.
A synthetic 94-Mbps 4K24 Main10 capacity probe using the pinned Jellyfin FFmpeg,
VA-API decode/scale/encode and BT.2390 SIMD tone mapping sustained about 17 fps
per stream with four streams on one Eva, and 32–34 fps with two each on two or
all four Evas. The eight-stream probe processed 60 seconds per stream.
With repeated live Immich CLIP/face/OCR requests during the eight-stream probe,
all video streams still sustained 30–34 fps and all ML requests succeeded.
The VA-API/Vulkan zero-copy path failed its frame-import test. These results do
not qualify real HDR picture quality, subtitle burn-in, client playback or
Jellyfin integration. The reproducible process-level probe is
[benchmark-eva-transcodes.py](../scripts/media/benchmark-eva-transcodes.py); use
existing disposable input samples on target nodes and save output outside Git.

The staged Eva integration is declared in
[ffmpeg-workers.yaml](../cluster/apps/media/jellyfin/ffmpeg-workers.yaml).
Four StatefulSet replicas use required host anti-affinity and one render-device
allocation each, placing one worker on every Eva. The generic device plugin
exposes only `/dev/dri/renderD128`; worker SSH and FFmpeg processes run as UID
1000 without a privileged container. A small root init sets permissions on the
worker's private temporary directory, without mounting host configuration.

The pinned [image build](../scripts/media/eva/image.nix) layers Python, OpenSSH
and [rffmpeg](https://github.com/joshuaboniface/rffmpeg) over the existing AMD64
Jellyfin image. It preserves the original Jellyfin FFmpeg binaries. The local
upstream patch verifies SSH host identities, reserves jobs under a lock, admits
two input-processing FFmpeg jobs per worker, reclaims dead reservations and
forwards process termination. Worker access accepts only the pinned FFmpeg and
FFprobe commands. External Secrets generates separate client and pool-host
Ed25519 identities with `CreatedOnce`; client private keys are absent from
workers, and workers have no Kubernetes API token or application database mount.

`jellyfin-shared-cache` is a separate 64-GiB CephFS RWX claim. Media mounts are
read-only on workers. The cache, transcodes, `TMPDIR`, extracted subtitles and
attachments, trickplay and metadata paths have identical names on the server
and workers. The private `jellyfin-eva-validation` Deployment has an empty,
disposable application database and no ingress. Its playback tests use a
synthetic source and do not modify the live library. The existing live Jellyfin
Deployment remains on Spark 1 until this path passes qualification.

For distributed transcoding, retain one Jellyfin server and one database writer.
A remote FFmpeg wrapper can select Eva workers for individual jobs; workers read
the media and write per-stream segments to shared cache paths, while the server
owns the library, users, playback sessions and HTTP delivery. This is compute
distribution, not Jellyfin application high availability. Before migration,
qualify the actual wrapper and shared media/cache/subtitle/temporary paths,
matching FFmpeg versions, job cancellation and worker loss, and real concurrent
HLS playback. [rffmpeg](https://github.com/joshuaboniface/rffmpeg) is the proposed
integration direction; workers must not run additional Jellyfin servers or open
its application database.

The intended worker layout uses all four Evas, preferring an idle worker before a
second transcode on one GPU. Admission must cap active transcodes per worker and
queue excess work; direct-play clients do not consume an encoder slot. Keep the
existing application database volume exclusive to the one server. Share only
media and the cache, extracted subtitle/attachment and temporary paths that
FFmpeg needs. Generate dedicated SSH identities through External Secrets, pin
host identities, restrict worker access to the FFmpeg transport, and use the
same immutable FFmpeg build on the server and workers. A missed worker or client
cancellation must stop the remote process and release its slot. These are
migration acceptance conditions, not deployed capabilities.

## Immich photo processing

[Immich's configuration](../cluster/apps/media/immich/configmap.yaml) declares
its PostgreSQL, Valkey and ML endpoints. It uses the **queue** Valkey store;
the separate `valkey-cache` deployment is not an Immich dependency here. Photo
storage and the ML model cache are separate RBD claims, distinct from the ARR
CephFS movie/music library. Solid arrows are requests; thick arrows are volume
I/O. The ML worker receives prediction inputs over its service, not a direct
mount of the photo library.

```mermaid
flowchart LR
    Client["Phone / browser"] -->|"HTTPS upload and API"| Edge["HAProxy / immich service"]
    Edge --> Server["Immich server / Eva pool"]
    Server -->|"SQL :5432"| PG["pg-media-rw / PostgreSQL + VectorChord"]
    Server -->|"Redis protocol :6379"| Queue["valkey-queue-primary / job state"]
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
