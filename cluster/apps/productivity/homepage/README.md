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

The six general-purpose node cards use Homepage's `prometheusmetric` widget. Ready state comes
from kube-state-metrics, temperatures come from node-exporter, and CPU and RAM
come from kubelet's `/metrics/resource` endpoint. In particular, RAM uses
`node_memory_working_set_bytes`, which is the same source used by `kubectl top`,
rather than node-exporter's `MemTotal - MemAvailable` calculation.

The two Spark cards form a headerless, full-width, two-column third row in both
dashboards. Their four metrics are CPU, GPU, RAM, and temperature (administrator)
or Ready, CPU, RAM, and temperature (client). GPU activity
uses DCGM's device utilization percentage, selected by hostname and deduplicated
with `max` so GPU time-slicing cannot inflate the value. RAM uses
node-exporter's `1 - MemAvailable / MemTotal`: kubelet working-set accounting
misses most GPU-backed unified memory on GB10. Temperature uses the SoC thermal
zone. Homepage's Prometheus widget fetches only four metrics, so GPU replaces
upload speed on the administrator dashboard only. Client metrics remain unchanged.

Each card links to the chart-provided Node Exporter USE Method dashboard in
Grafana with the matching node-exporter instance selected.
