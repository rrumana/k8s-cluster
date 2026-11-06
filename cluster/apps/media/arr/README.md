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
