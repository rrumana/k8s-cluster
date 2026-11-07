# ARR networking

The nine containers share a network namespace and Gluetun's VPN kill switch.
The deployment remains on Eva 3 because of its local temporary storage and
node-specific bulk-volume alias. Its Recreate strategy also means changing
any container image restarts the shared VPN connection.

## Proton selection and credentials

Gluetun uses its built-in `protonvpn` provider with a registered WireGuard
client key from `kv/apps/media/gluetun-env`. Country, city, P2P support and four
hostnames select a Los Angeles server pool. The hostnames' IPv4 addresses and
server public keys were checked against the Gluetun maintainer's November 1,
2026 catalog. Server public keys come from Gluetun's catalog; custom endpoint
and server-key overrides are deliberately absent from the Kubernetes Secret.

When refreshing the pool, check the current
[provider catalog](https://github.com/qdm12/gluetun-servers/blob/main/pkg/servers/protonvpn.json)
and update `SERVER_HOSTNAMES` together with any necessary image/catalog update.
The hostname filter requires maintenance if those hosts are retired. Multiple
hosts allow retries to select another server instead of retrying one fixed IP.

A replacement WireGuard profile must enable NAT-PMP/port forwarding. Keep its
private key in Vault; never commit the downloaded profile. Refresh the
ExternalSecret and increment the deployment's credentials annotation when
changing the client key. The Vault version and deployment revision are
separate counters. Earlier profiles and incident audits are retained privately
on the personal PC under `~/cluster-migration-state/arr-vpn-investigation-20261106`.

## Health and recovery

The `pf-sync` readiness probe makes a fresh external HTTPS request through the
VPN, using independent fallback targets. Gluetun's own port 9999 endpoint
retains the previous result while its periodic checks and retries run, so it
does not establish that the data path works at that instant.

All seven UI/API Services intentionally publish unready addresses. This keeps
administration available while the VPN readiness check fails; the existing
ingress authentication and network policies remain in force. This is suitable
for the single Recreate pod and should be reviewed if the stack is split into
independently replicated workloads.

Gluetun performs VPN reconnection. The port-forwarding sidecar reconciles the
new forwarded port and binds qBittorrent to `tun0`; during a disconnect it
resets the listener to loopback. Native health checks and NAT-PMP timeouts can
make recovery take several minutes. In the controlled November 6 test it took
about five minutes, with no pod or container restart. Kubernetes detected the
failure in 33 seconds, and all seven Services plus Seerr through LAN ingress
remained accessible while the pod was unready.

Gluetun has a 384 MiB Go soft memory budget and a 1 GiB container ceiling. Its
request remains 256 MiB. The previous 512 MiB ceiling caused a confirmed
container memory kill during VPN failures. The controlled recovery peaked at
about 466 MiB without a restart. Healthy usage was substantially lower.

`ArrVpnUnavailable` tracks sustained failure of the active connectivity probe;
`ArrVpnMemoryKill` tracks recent Gluetun memory kills. Notification delivery is
configured centrally in Alertmanager. These rules do not themselves configure
an email destination.

## November 6 diagnosis

Gluetun's image was unchanged by the initial ARR application update. Both the
original San Jose endpoint and a newly supplied Salt Lake City endpoint failed
WireGuard handshakes from this WAN. The Salt Lake City failure reproduced in
Gluetun outside Kubernetes and with native WireGuard outside pod networking.
The profile's endpoint and server key matched the current provider catalog.

Both the old and replacement client keys worked against a Los Angeles server.
This establishes an endpoint/path-specific failure rather than a lost client
credential. It does not distinguish a fault at Proton from a fault along that
endpoint's network path. Router state exhaustion and increasing Ethernet error
counters were not observed during these tests.

The recovery test blocked VPN transport while keeping UI ports allowed, then
allowed alternative pool members while retaining the original block. Gluetun
selected a different server and recovered without restarting containers. The
temporary rules were removed, the original PVC identities were preserved, and
all 1,273 pre-existing torrent hashes were retained.

## November 6 follow-up: tracker traffic and adapter recovery

The next six-hour capture contained 19 periodic health failures and 695 failed
startup checks. NAT-PMP and direct HTTPS failed as well as DNS. During a live
failure, Eva 3's ordinary HTTPS still worked, while the VPN gateway and external
HTTPS through the tunnel failed. WAN captures showed bidirectional WireGuard
handshake traffic, but the tunnel's last successful handshake stopped advancing.
These observations locate the failure in the VPN connection/path; they do not
identify a provider-side enforcement rule. There was no matching router block,
IDS process, or exhausted router/node connection table.

Each recently failing endpoint became usable again about an hour later. Similar
[community reports](https://www.reddit.com/r/ProtonVPN/comments/1wu28t6/proton_servers_vpn_plus_keep_kicking_me_off_p2p/)
suggest provider anti-abuse limits, but that remains an inference. Reducing peer
connections from 1,000 to 400, connection attempts from 150/s to 20/s, and HTTP
tracker concurrency from 50 to 20 did **not** by itself prevent another failure.

The 1,273 torrents contained 20,837 tracker entries (median 13, maximum 166 per
torrent), with both `announce_to_all_trackers` and `announce_to_all_tiers`
enabled. The primary tracker was UDP for 1,147 torrents. The
[libtorrent settings reference](https://libtorrent.org/reference-Settings.html)
distinguishes HTTP announce concurrency from tracker fan-out: the HTTP limit
does not bound UDP tracker requests. Repeated reconnects can reannounce this
large tracker set. Both fan-out options are now false, restoring normal
multi-tracker fallback without deleting trackers or changing torrent queues.
Local peer discovery is off for the VPN-bound client. Peer exchange remains
available and DHT remains in its previous disabled state. The 400/20/20 limits
were used for the initial observation, but were not independently established
as necessary after the tracker fix. The performance follow-up restores the
owner's original 1,000 peer connections, 150 outgoing connections/s, and 50
concurrent HTTP announces. Bandwidth limits remain unlimited. Tracker fallback
and verified adapter recovery remain enabled.

The initial application update changed qBittorrent 5.2.3/libtorrent 2.0.13 to
5.3.0/2.1.2; Gluetun's pinned 3.41.3 image did not change. The pre-upgrade
configuration backup confirms that announcing to every tracker and the 150/s
connection setting already existed. The upgrade did not flip those settings.

Libtorrent 2.1 [introduced WebTorrent](https://github.com/arvidn/libtorrent/blob/v2.1.2/ChangeLog).
A consistent SQLite backup and the running API both show a WebSocket tracker on
760 torrents. The new binary includes libdatachannel/WebRTC code. An isolated
comparison with five identical, synthetic WebSocket-tracker torrents settled at
one UDP socket on 5.2.3/2.0.13 and 51 on 5.3.0/2.1.2. Both canaries denied all
outside egress and used a documentation-only STUN destination. No production
credentials, torrent metadata, or data volumes were used. This establishes a
new source of UDP negotiation activity even before an external tracker can be
reached. In production, normal tracker fallback reduced an observed burst of
about 1,800 UDP sockets to four. It is a strong candidate for triggering the
VPN instability; the precise provider/path failure mechanism remains unproven.
The comparison and its cleanup receipts are retained on the personal PC.
A second isolated test used the same new image and five torrents with a working
local UDP tracker ahead of a WebSocket tracker. With the 400/20/20 limits held
constant, announce-to-all produced 52 UDP sockets; normal fallback produced two.
Both cases successfully contacted the UDP tracker. This verifies that the
tracker policy targets the reproduced behavior. It avoids unnecessary WebTorrent
negotiation when a normal tracker works; it is not a global WebTorrent disable.

The upstream [adapter-recovery issue](https://github.com/qbittorrent/qBittorrent/issues/21288)
and still-open [recovery proposal](https://github.com/qbittorrent/qBittorrent/pull/24992)
match the separate symptom of a healthy returning VPN requiring a manual
adapter toggle. Gluetun's own
[forwarding instructions](https://github.com/qdm12/gluetun-wiki/blob/main/setup/advanced/vpn-port-forwarding.md)
and the supplied
[community guide](https://www.reddit.com/r/gluetun/comments/1kpbfs2/the_definitive_howto_for_setting_up_protonvpn/)
also cover resetting the listener after forwarding changes.

The forwarding sidecar now detects changes in the tunnel's kernel interface
index and IPv4 address, including same-address/same-port recreation. It resets
to loopback, waits a complete polling interval, confirms the loopback preference
and closure of the tunnel listener, then restores `tun0` restricted to IPv4.
It marks recovery successful only after the real TCP listener exists at the
tunnel address and forwarded port. A missing listener for three polls triggers
another rebind even if the port file and interface name did not change. It
never selects `Any interface`, and does not pause/resume torrents or restart
Gluetun. The existing kill switch and external connectivity probe remain enabled.

Fifteen offline regression cases and an isolated qBittorrent 5.3.0 canary cover
same-port adapter recreation, port changes, a missing adapter with a stale port
file, and accepted preferences without a listening socket. The canary used an
isolated dummy interface, no production credentials or torrent volumes, and was
removed afterwards. A consistent SQLite resume backup passed `integrity_check`
on the personal PC before the production rollout. Private captures and rollback
settings are retained under
`~/cluster-migration-state/arr-investigation-20261107` on that PC.

The closing 30-minute observation contained 180 samples and 360 successful fresh
HTTPS probes, with no health-triggered VPN restart or tunnel identity change.
Uploads peaked at 105.8 MB/s, with 128.9 GB uploaded since the replacement pod
started. Argo reported ARR Synced/Healthy and all nine containers were Ready.
All original torrent hashes remained present. Sonarr, Radarr, Lidarr and
Prowlarr reported no health issues after refreshed checks. All download-client
checks and Prowlarr indexer connection tests passed. The earlier SubsPlease
movie and Nyaa music category tests still returned no matching results; these
also occurred in the earlier November 6 baseline and were not changed here.
All six LAN UI routes passed TLS and returned expected login redirects. These
checks do not constitute a human login or an external test of the direct-WAN
route. Longer operation is needed to establish sustained stability.

## Original connection limits restored and observed

The initial 30-minute qualification above used 400/20/20; it did not establish
that those reductions were necessary after correcting tracker fan-out. At the
owner's request, the original settings were restored in the running client and
the GitOps startup policy:

| qBittorrent API setting | Temporary reduction | Restored value |
| --- | ---: | ---: |
| `max_connec` | 400 | 1,000 |
| `connection_speed` | 20/s | 150/s |
| `max_concurrent_http_announces` | 20 | 50 |

After a full ARR pod replacement, a one-hour production observation from
01:59–02:59 UTC on November 7 contained 360 samples and 720 successful fresh
HTTPS probes. There were no observed data-path failures, VPN restarts,
container restarts, tunnel identity changes, or missing tunnel TCP listeners.
Peer connections ranged from 809 to 993. Uploads peaked at 99.7 MB/s, with
219.1 GB uploaded across the sampled interval. All 1,273 original torrent hashes
were retained; all nine containers were Ready and Argo reported Synced/Healthy.
The actual listener matched the forwarded port and remained bound to `tun0`.

Thread settings were measured without changing them: `async_io_threads=16`
and `hashing_threads=4`, with 25–26 actual process threads. The persisted client
settings apply because `QB_RECONCILE_PERFORMANCE=false`. Average CPU use was
0.245 cores; the busiest one-minute average was 0.338 cores against a two-core
quota, with no CPU throttling. Only two of 60 resource samples contained queued
disk jobs, peaking at five, and neither read nor write cache overload registered.
A second 30-second profile during roughly 96 MB/s uploading used 0.332 cores
in total; its busiest individual thread averaged 0.111 cores. These measurements
do not support increasing threads at the observed load. See libtorrent's
[threading description](https://www.libtorrent.org/hacking.html#threads).

The original numerical limits remain enabled, alongside normal tracker fallback
and verified adapter recovery. Peer demand was uncontrolled, so this is a
stability qualification rather than a before/after speed benchmark or proof of
24/7 line-rate seeding. An hour without observed failures does not establish
weeks-long stability. Private settings snapshots, observations and thread
profiles are retained on the personal PC under
`~/cluster-migration-state/arr-original-settings-20261107`.
