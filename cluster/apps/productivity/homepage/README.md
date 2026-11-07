# Homepage

Runtime widget credentials are sourced from Vault through External Secrets.

The private `dash.rcrumana.xyz` ingress is protected by Authentik forward auth
for the everyday `admin` identity only. The Cilium policy requires UI traffic
to pass through HAProxy. Widget API traffic continues to use internal services
and its existing machine credentials. See
[the rollout and recovery procedure](../../../../docs/admin-forward-auth.md).

## Vault Paths

Most Homepage-only values should live at:

```bash
kv/apps/productivity/homepage-env
```

The qBittorrent widgets reuse the existing media secrets:

- `kv/apps/media/qb-webui-creds`

## Homepage Values

Set these properties on `kv/apps/productivity/homepage-env` as needed:

```text
HOMEPAGE_VAR_ARGOCD_TOKEN
HOMEPAGE_VAR_GRAFANA_USERNAME
HOMEPAGE_VAR_GRAFANA_PASSWORD
HOMEPAGE_VAR_UPTIME_KUMA_SLUG
HOMEPAGE_VAR_OPNSENSE_KEY
HOMEPAGE_VAR_OPNSENSE_SECRET
HOMEPAGE_VAR_OPNSENSE_WAN
HOMEPAGE_VAR_UNIFI_SITE
HOMEPAGE_VAR_UNIFI_API_KEY
HOMEPAGE_VAR_AUTHENTIK_API_KEY
HOMEPAGE_VAR_JELLYFIN_API_KEY
HOMEPAGE_VAR_IMMICH_API_KEY
HOMEPAGE_VAR_JELLYSEERR_API_KEY
HOMEPAGE_VAR_SONARR_API_KEY
HOMEPAGE_VAR_RADARR_API_KEY
HOMEPAGE_VAR_LIDARR_API_KEY
HOMEPAGE_VAR_PROWLARR_API_KEY
```

The `homepage-env` Kubernetes Secret is consumed with optional `envFrom`, so the
deployment can start before this Vault path exists. Environment-backed Homepage
config values are read at process start, so roll the pods after adding or
changing Vault values.

The Nextcloud widget reads its username and password directly from the
`nextcloud-admin` Secret used by the Nextcloud deployment. Do not duplicate
those credentials in `homepage-env`.

## Static Settings Revalidation

Homepage caches the rendered `settings.yaml` separately in each replica. The
container `postStart` hook calls the local `/api/revalidate` endpoint so every
replica starts with the mounted layout settings. Keep the config revision
annotation current when changing the ConfigMap so all replicas roll and
revalidate together.

## Node Cards

The six node cards use Homepage's `prometheusmetric` widget. Ready state comes
from kube-state-metrics, temperatures come from node-exporter, and CPU and RAM
come from kubelet's `/metrics/resource` endpoint. In particular, RAM uses
`node_memory_working_set_bytes`, which is the same source used by `kubectl top`,
rather than node-exporter's `MemTotal - MemAvailable` calculation.

Both dashboards use one six-card grid ordered Eva 1–4, Spark 1–2. It has three
columns on wide screens and two on medium screens, so Eva 4 and the Sparks share
the second wide row. The administrator Spark metrics are GPU, RAM, temperature,
and upload; client Spark metrics remain Ready, CPU, RAM, and temperature. GPU activity
uses DCGM's device utilization percentage, selected by hostname and deduplicated
with `max` so GPU time-slicing cannot inflate the value. RAM uses
node-exporter's `1 - MemAvailable / MemTotal`: kubelet working-set accounting
misses most GPU-backed unified memory on GB10. Temperature uses the SoC thermal
zone. Upload sums `node_infiniband_port_data_transmitted_bytes_total` rates for
the four ConnectX-7 RoCE ports, including the two active interconnect rails.
These hardware counters include RDMA traffic; neither the LAN NIC nor Wi-Fi is
included. The Spark health dots probe the exporter landing page rather than
`/metrics`, whose CPU-frequency collector can hang on GB10. The dot measures
exporter reachability; Kubernetes Ready state is checked independently by the
cluster monitoring system. The existing Spark Prometheus scrape excludes only
the faulty CPU-frequency collector.

Each card links to the chart-provided Node Exporter USE Method dashboard in
Grafana with the matching node-exporter instance selected.

## Application integrations

- UniFi's `site` is the display name `Default`, not the internal identifier
  `default`. The existing API key is retained. The WLAN status, wireless users
  and wireless devices fields are used because this installation has no UniFi
  gateway reporting WAN uptime. The display name is stored in
  `HOMEPAGE_VAR_UNIFI_SITE`.
- Uptime Kuma uses the `homepage` status-page slug, not an API key. That page
  contains the ten existing active monitors; monitor URLs and tags are omitted.
  The entire external Kuma hostname retains its existing Authentik protection.
  A native transactional MariaDB dump preceded page creation. Adding or removing
  monitors does not automatically change page membership; edit the page in Kuma.
- Authentik uses native widget version 2. The `homepage-metrics` service account
  has only `authentik_core.view_user` and `authentik_events.view_event` through
  the `Homepage metrics readers` role. Its `homepage-metrics-api` token is stored
  in Vault as `HOMEPAGE_VAR_AUTHENTIK_API_KEY`. It has no user-write permissions
  and is not projected into the client dashboard. The separate
  `homepage-authentik-metrics` NetworkPolicy admits only administrator Homepage
  pods in `productivity` to the Authentik server's HTTP port 9000 and its native
  Linkerd sidecar transport on 4143.
- Hypermind uses its existing `/api/stats` endpoint. The peer array is displayed
  as the direct peer count; known peers and heartbeat counters retain their
  existing mappings. Its host-network listener on port 3000 was unreachable
  from other nodes because of the Eva host firewall; a scoped Pod-subnet rule
  in `cluster-node/modules/networking.nix` fixes that path. Local Homepage
  requests had worked while remote replicas timed out, and `hideErrors` hid
  the failed integration. A packet capture and before/after requests from both
  replicas and the remote preview confirmed the fix without restarting Hypermind.

## Widget refresh and failure handling

The captured first requests to several applications went to retired Pod IPs and
failed in Linkerd with `No route to host`; subsequent requests reached current
endpoints. Homepage's HTTP agent retained idle connections across application
rollouts. `runtime/agent-policy.cjs`, loaded with `NODE_OPTIONS`, limits idle
HTTP/HTTPS agent sockets to five seconds using Node's public agent hooks. It
restores the previous active timeout on reuse and leaves active requests alone.
This trades a little connection setup overhead for avoiding long-lived pins to
retired endpoints. The stock Homepage image and authentication remain intact.

Homepage's native `hideErrors` returns an empty widget. The dashboards instead
load `runtime/widget-resilience.js` through the supported `custom.js` mechanism:

- Only same-origin, read-only `/api/services/proxy` requests are handled.
  Writes, login, revalidation, site-health probes and other requests pass through.
- Transient failures get at most two additional attempts with short jittered
  delays and an eight-second timeout per attempt. Authentication/configuration
  HTTP errors are not repeatedly requested; caller cancellation is respected.
- Recent successful responses can remain visible for up to two minutes, marked
  **Stale** with the last successful update time. Expiry marks them unavailable
  even when a widget does not poll; expired values are hidden. Successful recovery
  clears the badge. Data is held only in the current page's memory, bounded to
  16 MiB of response strings, 256 entries, and 2 MiB per response.
- Persistent errors retain accessible diagnostic details with a quiet appearance.
  Widget height is reserved to reduce layout jumps. Application health indicators,
  readiness, monitoring and alerts are independent of this display grace.

The runtime JavaScript and shared stylesheet are intentionally identical in the separate administrator and
client deployments; the configuration test checks this. Runtime ConfigMap hashes
roll the deployments when these files change. Changing the ordinary configuration
still requires updating the configuration revision annotation.

Run `node --test scripts/tests/test_homepage_runtime.cjs` and
`python scripts/tests/test_homepage_sparks.py` (PyYAML required). The runtime
tests include a simulated endpoint replacement and a long active request.
Private before/after captures, provisioning receipts and the Kuma backup are on
the administration PC under `~/cluster-migration-state/homepage-repair-20261107`.
The owner-selected Carbon & jade palette is defined in `runtime/dashboard.css`.
Its CSS gradients replace the former blue background, with jade accents and
neutral dark surfaces. Warning/danger highlights retain their existing colors.

## Compact visual layout

`runtime/dashboard.css` is the authoritative shared stylesheet, mounted as
`custom.css` from the hashed runtime ConfigMap. CSS changes roll both dashboards
automatically; settings/services changes still need a config revision bump.
The stock image supports `cardStyle: hairline`, `blockStyle: refined`,
`font: plexData` and `iconStyle: theme`. Shared padding, icon frames, tabular
values and quieter labels unify the cards. Media launchers use a compact grid
beside the calendar. Section order is retained; Infrastructure uses four
columns with Argo CD, OPNsense, Authentik and Grafana on the first wide row,
then Ceph, Gitea, Harbor and Qdrant. Headscale is removed from this dashboard.

An administrator-only notices strip precedes the existing sections. It counts
firing critical/warning Prometheus alerts and distinct active Ceph health-detail
names. These are separate counts and must not be added together as unique
incidents. Ceph health state maps its native 0/1/2 metric to Healthy/Warning/Error;
an absent value maps to Unknown. Zero firing alerts does not prove every target
is reachable. The Ceph card shows OSDs up/down, unclean PGs and actual capacity
usage. Harbor shows an unavailable-component count instead of a binary health
percentage. Success-rate and resource-utilization percentages remain.

Client node readiness uses the original kube-state-metrics query and thresholds.
CSS renders its native `data-highlight-level` as Ready/Not ready/Unknown in a
header pill, replacing the visual 100% marker. No readiness data is fabricated;
the existing stale/expiry handling still applies. Hidden calendar source cards
remain hidden. No alerting, authentication or application behavior is changed.

The follow-up polish centers values directly over labels, including mixed
three/four-field cards. Node upload values use exactly the same font size as
the accompanying CPU/GPU/RAM/temperature values; their wider column handles
units without shrinking the text. Native greeting/date widgets and a decorative
footer divider provide deliberate page boundaries. Footer controls remain hidden.

The administrator media trial contains Jellyseerr/Sonarr, Radarr/Lidarr, then a
full-width qBittorrent card. All five have native integrations. Seerr shows
pending/approved requests; Sonarr, Radarr and Lidarr show library,
wanted and queued counters. Detailed queue listings and per-torrent progress
rows are disabled in Homepage to keep card heights predictable. This changes
only the dashboard display. qBittorrent uses its natural summary height and
keeps four counters in one row, with wider rate columns. The calendar frame can
grow to meet the media panel; qBittorrent is no longer stretched to fill it.
Prowlarr is removed from the dashboard; its service remains unchanged.

The torrent summary uses two native Custom API widgets with the existing
username/password via qBittorrent 5.2+'s Basic auth. The main-data endpoint
provides global upload/download rates and the actual total peer connections;
the completed-filter torrent endpoint preserves the old Seed count, renamed
Torrents. CSS orders the four fields Upload, Download, Torrents, Connections.
No new credentials or authentication exceptions are introduced.

Harbor's status dot probes the core API's Kubernetes readiness path,
`/api/v2.0/ping`. Grafana's probes `/api/health`, including its database check.
These use internal Services; Harbor's unavailable-component counter remains the
separate aggregate dependency view.
