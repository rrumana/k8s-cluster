# Media

Application definitions are under [cluster/apps/media](../cluster/apps/media).
ARR can schedule on any Eva storage-plane node; it is no longer pinned to Eva 3.
Jellyfin remains on Spark 1, Immich's server runs on an Eva and its machine
learning service remains on Spark 2. These singleton deployments use `Recreate`;
updates can interrupt playback, downloads or photo processing.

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

Immich ML uses the native ARM64 CUDA build in
[Dockerfile.immich](../scripts/media/spark/Dockerfile.immich). Rebuild it together
with every Immich server upgrade and pin the published digest. Preserve the
Python/OpenSSL ABI pairing and remove CPU ONNX Runtime before installing GPU
ORT. Build/import checks alone are insufficient: test full service startup,
an actual CUDA operation with CPU fallback disabled, and a cached prediction
through the server-to-ML path. Model selection and request/job concurrency are
separate settings; increasing them can exhaust shared host memory.

## Recovery

Preserve existing PVC/PV identities, application login/SSO secrets and a matched
database/filesystem recovery set. Jellyfin rollback needs its old config data
alongside the old image. Immich needs PostgreSQL with the required VectorChord
extensions, photos and matching settings; a database archive alone does not
back up the photo library. ARR config/resume state and the media library are
also separate recovery requirements. Restore into isolated storage before
switching a production application to recovered data.

Private PC recovery sets remain under
`~/cluster-migration-state/jellyfin124-20261106` and
`~/cluster-migration-state/immich336-20261106`. Jellyfin's fresh mutable-settings
overlay belongs with its full config archive. Immich's database archive is
independent of Ceph; the retained photo/model-cache snapshots are not. Keep
these copies until recurring independent protection is proven; see
[storage-backups.md](storage-backups.md).
