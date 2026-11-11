# Cluster Application and Platform Guide

This document describes the declared shape of the live `k8s-cluster` repo.
It follows the manifests in this repository rather than a one-off runtime
snapshot.

## Scope and assumptions

- Three control-plane nodes: `eva-1`, `eva-2`, `eva-3`, also hosting storage and applications. `eva-4` is a storage/application worker with three NVMe OSDs. Melchior, Casper, and Balthasar are retired.
- GitOps model: Argo CD root app syncs `cluster/platform/gitops/argocd`, which fans out into platform and workload `Application` objects
- This guide focuses on active or intended state and ignores removed migration artifacts

## Quick app catalog

### Platform and operations apps

| App | One-sentence description |
|---|---|
| Argo CD | Continuously syncs Kubernetes resources from this Git repo so declared and live state stay aligned. |
| Cilium | Provides pod networking, service routing, and network policy with an eBPF datapath. |
| Hubble | Provides flow visibility for Cilium traffic. |
| MetalLB | Assigns and advertises bare-metal `LoadBalancer` IPs on the LAN. |
| HAProxy Ingress | Terminates HTTP(S) traffic and routes hostnames and paths to cluster services. |
| cert-manager | Requests, renews, and manages TLS certificates with Let's Encrypt DNS-01. |
| Linkerd | Adds mTLS, service-to-service telemetry, and policy controls. |
| Vault | Central secret store for cluster credentials, tokens, and keys. |
| External Secrets | Syncs selected Vault values into native Kubernetes `Secret` objects. |
| Harbor | Internal registry, proxy cache, and OCI chart mirror used for runtime images and chart sources. |
| Renovate | Daily dependency discovery against upstream sources, with reviewable changes and verified Harbor promotion through Gitea. |
| Rook/Ceph | Distributed block and filesystem storage for most persistent workloads. |
| Snapshot Controller | Enables CSI snapshots for Ceph-backed volumes. |
| VolSync | Retains paused snapshot + restic definitions that fail closed until a replacement object-storage target is selected. |
| kube-prometheus-stack | Prometheus Operator stack providing persistent metrics, alerting, node monitoring, and Grafana. |
| OpenSearch Operator | Manages the shared OpenSearch cluster used for centralized logs and future search workloads. |
| Data Prepper | Receives cluster log events and writes normalized daily indices into OpenSearch. |
| Fluent Bit | Node-level log collector that tails pod logs and forwards them to Data Prepper. |
| metrics-server | Publishes pod and node metrics consumed by autoscaling and ops tooling. |
| VPA | Produces right-sizing recommendations across the workload set. |
| descheduler | Periodically evicts pods under policy to improve placement and balance. |
| egress-qos | Shapes outbound bandwidth for pods labeled `traffic-tier=bulk-seed`. |

### Data platform apps

| App | One-sentence description |
|---|---|
| CloudNativePG operator | Manages lifecycle and failover for PostgreSQL clusters; object-store backups are currently disabled. |
| `pg-ai` | Shared PostgreSQL cluster for AI workloads. |
| `pg-media` | Shared PostgreSQL cluster for media workloads. |
| `pg-platform` | Shared PostgreSQL cluster for platform and infrastructure services. |
| `pg-productivity` | Shared PostgreSQL cluster for productivity apps. |
| `pg-other` | Shared PostgreSQL cluster for miscellaneous workloads. |
| `valkey-cache` | Shared replicated cache tier with LRU eviction and no persistence. |
| `valkey-queue` | Shared replicated queue/state tier with AOF-backed persistence and no-eviction behavior. |
| `qdrant` | Internal three-peer vector database cluster with authenticated TLS APIs. |

### User-facing and domain apps

| App | One-sentence description |
|---|---|
| OpenWebUI | Live public AI interface: two replicas on distinct Evas with Authentik SSO and shared PostgreSQL, Valkey, and Qdrant. |
| vLLM / LiteLLM | Live two-Spark GLM-5.3-Flash EXL3/DFlash inference behind the two-replica LiteLLM gateway; optional Qwen RAG workers are parked. |
| arr-stack | Main media automation pod bundling qBittorrent, Servarr apps, Jellyseerr, FlareSolverr, and Gluetun. |
| Jellyfin | Self-hosted media streaming server. |
| Plex | Self-hosted media streaming server with native-client LAN exposure. |
| Immich | Self-hosted photo and video backup platform with ROCm-backed ML workers. |
| Nextcloud | Private cloud suite for files, collaboration, and extensions. |
| Collabora | Web office editor integrated with Nextcloud. |
| UniFi OS Server | Self-hosted UniFi appliance stack exposed through ingress and MetalLB. |
| Uptime Kuma | Uptime dashboard and endpoint monitor. |
| Vaultwarden | Bitwarden-compatible password manager server. |
| Whiteboard | Lightweight collaborative whiteboard currently used mainly with Nextcloud. |
| Elasticsearch | Search backend currently used by Nextcloud. |
| Headscale | Self-hosted Tailscale-compatible coordination server. |
| Headscale UI | Restricted browser UI for Headscale. |
| Hypermind | Experimental host-networked shared map/chat service. |
| OPNsense service bridge | In-cluster proxy path to the external router UI/API endpoint. |
| Portfolio (prod) | Production personal site deployment. |
| Portfolio (staging) | Staging deployment for the same site. |

## 1) Core platform foundation

### GitOps and namespace layout

- Argo CD manages nearly everything in this repo.
- The root app fans out into platform apps, shared app scaffolding, and per-workload applications.
- Shared ingress definitions live under `cluster/apps/shared/ingress`.
- Harbor keeps its own chart-managed ingress instead of using the shared ingress bundle.
- Active workload namespaces are `ai`, `media`, `productivity`, `other`, and `web`.
- Active platform namespaces include `argocd`, `cert-manager`, `cnpg-system`, `metallb-system`, `ingress-haproxy`, `service-mesh`, `rook-ceph`, `security`, `backup`, `databases`, `harbor`, `automation`, `monitoring`, `search`, and `scheduling`.

### Cluster networking: Cilium + Hubble

- Cilium is the cluster CNI and datapath, including kube-proxy replacement behavior.
- Hubble is enabled for flow visibility.
- Cilium is bootstrap-managed from `cluster/bootstrap/cilium` rather than through Argo CD.

### North-south networking: MetalLB + HAProxy Ingress

- MetalLB advertises bare-metal `LoadBalancer` addresses on the LAN with L2 mode.
- The default IP pool is `192.168.1.230-192.168.1.250`. MetalLB advertises it
  on the active LAN interface names used by the control-plane and Eva storage
  nodes: `enp195s0`, `enp196s0`, and `enp5s0f1np1`.
- HAProxy Ingress is the main HTTP(S) entrypoint and is exposed at `192.168.1.230`.
- Two ingress classes are defined:
- `haproxy`: default or broader-exposure traffic profile
- `haproxy-restricted`: restricted profile, usually combined with source allowlists

### TLS automation: cert-manager

- cert-manager runs in HA form with 2 controller replicas and 2 replicas each for webhook and cainjector.
- Let's Encrypt production and staging `ClusterIssuer` objects are declared.
- DNS-01 challenges use Cloudflare API credentials.
- A wildcard certificate for `rcrumana.xyz` and `*.rcrumana.xyz` is maintained for default ingress use. The former `*.k8s.rcrumana.xyz` application domain is retired.

### Service mesh: Linkerd

- Linkerd is installed as coordinated CRD, CNI, control-plane, identity, and viz applications.
- CNI mode avoids init-container privilege requirements in meshed workloads.
- Many user-facing apps have Linkerd injection enabled, with opt-out or opaque-port exceptions where needed.
- Linkerd Viz is configured to use the shared Prometheus instance in `monitoring` rather than its bundled Prometheus.

### Observability

- `kube-prometheus-stack` runs in `monitoring` and provides Prometheus Operator CRDs, Prometheus, Alertmanager, node monitoring, and Grafana.
- Grafana is exposed through restricted ingress at `grafana.rcrumana.xyz`.
- The `search` namespace hosts the shared OpenSearch log cluster plus Data Prepper and Fluent Bit.
- Cluster logs are collected from Kubernetes node log paths by Fluent Bit, forwarded to Data Prepper, and written into daily `logs-*` indices in OpenSearch.
- The dated [OpenSearch and app-replicated storage audit](opensearch-app-replicated-storage-audit.md)
  records the deferred retention, collector-reliability, mapping, and RBD trim
  follow-up that must wait until the current storage transfers are complete and
  Ceph is healthy.

### Registry and operational helpers

- Harbor is exposed at `https://harbor.rcrumana.xyz`.
- Harbor uses shared PostgreSQL from `pg-platform-rw.databases.svc.cluster.local` and chart-managed internal Redis.
- Harbor is used for private images, proxy-cache projects, and mirrored OCI charts.
- Harbor pull credentials are distributed by `ExternalSecret` on a per-namespace basis.
- Renovate runs as a CronJob in `automation` at `09:15` America/Los_Angeles on the 1st and 15th of each month.
- `metrics-server` runs in `kube-system`.
- VPA components run in `scheduling`, with workload VPA objects generally set to recommendation-only mode.
- Descheduler runs in `scheduling`.
- `egress-qos` runs host-networked on every node and shapes pods labeled `traffic-tier=bulk-seed`.

## 2) Storage, snapshots, backups, and recovery

### Primary storage: Rook/Ceph

- Rook declares 15 NVMe OSDs across four storage hosts: four each on `eva-1`–`eva-3`, and three on `eva-4`. Boot drives are excluded from the explicit by-id device inventory.
- Ceph public and replication traffic both use the primary LAN `192.168.1.0/24`.
- The main storage interfaces exposed to Kubernetes are:
- `ceph-block-critical`: 3x RBD for critical, non-replicated application data
- `ceph-block-app-replicated`: 2x RBD for application-replicated data stores
- `cephfs-bulk`: EC 2:1 CephFS for reconstructible media and model data
- `cephfs-replicated`: 3x CephFS for critical shared data
- The Ceph dashboard is exposed through ingress at `ceph.rcrumana.xyz`.

### Volume snapshots

- CSI snapshot support is installed in `kube-system`.
- `ceph-block-snap` is the default `VolumeSnapshotClass`.
- `ceph-filesystem-snap` is also defined for CephFS-backed volumes.

### Backup engines

- VolSync runs in `backup`.
- Replication sources are declared across `ai`, `media`, `productivity`, `other`, and selected `databases` PVCs, but every source is paused.
- The common object-store credential points at a non-routable `.invalid` placeholder so the paused definitions fail closed.
- CloudNativePG scheduled backups are suspended, WAL archiving is skipped, and the clusters have no active object-store backup block.
- A replacement S3-compatible endpoint and retention policy have not yet been selected.

### Emergency dump operation

- `scripts/emergency-cluster-dump.sh` and `docs/emergency-dump-runbook.md` create a human-readable emergency bundle under `/NAS/dump`.
- The dump is intended as an operational recovery aid, not a replacement for VolSync or CNPG backups.
- It includes selected app data copies, exported secrets, and cluster configuration snapshots for the workloads it covers.

### External service bridges

- The repo defines service bridges to systems outside Kubernetes:
- OPNsense at `192.168.1.1:4443`

## 3) Shared data platforms

### PostgreSQL platform (CloudNativePG)

- The CloudNativePG operator runs in `cnpg-system`.
- Five shared PostgreSQL clusters run in `databases`, all with 3-instance HA layouts:
- `pg-platform`
- `pg-media`
- `pg-ai`
- `pg-productivity`
- `pg-other`
- Each cluster exposes the usual CNPG service set such as `*-rw`, `*-ro`, and `*-r`.
- Persistent storage for all CNPG clusters uses Ceph block volumes.

### Valkey platform

- Four Helm-managed Valkey releases serve cache, queue, AI and Gitea workloads in `databases`.
- `valkey-cache` runs 1 primary plus 2 replicas, no Sentinel, no persistence, `allkeys-lru`, and a 1 GiB maxmemory cap.
- `valkey-queue` runs 1 primary plus 2 replicas, no Sentinel, AOF persistence on Ceph block PVCs, and `noeviction`.
- Current client targets are:
- `valkey-cache-primary.databases.svc.cluster.local:6379`
- `valkey-queue-primary.databases.svc.cluster.local:6379`
- AI and Gitea each use three distinct-Eva nodes with Sentinel. Gitea's store remains nonpersistent; its durable application records are in PostgreSQL and the repository volume.
- Valkey uses the standard vendor data image; Renovate tracks its next packaged release. See the [Valkey runbook](../cluster/platform/base/data/data-definitions/valkey/README.md) for the current security-package gap and failover limits.
- VolSync sources for queue replica PVCs remain paused until a replacement backup destination is available.

### Qdrant platform

- The official Qdrant community chart deploys three peers in `databases`; the
  commercial Qdrant Enterprise Operator is not installed.
- Hard anti-affinity places the three peers on distinct Evas. Every peer has a
  50 GiB Ceph RBD data claim and a separate 50 GiB snapshot claim.
- New collections default to replication factor 2, write consistency 1, and
  strict mode. Client applications can explicitly override collection layout.
- REST and gRPC are cluster-internal, authenticated, and protected by native
  TLS; there is no Ingress or `LoadBalancer` service.
- Prometheus scrapes all peers, Grafana provisions a Qdrant dashboard, and the
  VPA applies bounded, requests-only in-place resizing without eviction fallback.
- The client and first-sync contracts are documented in the
  [Qdrant cluster README](../cluster/platform/base/data/data-definitions/qdrant/README.md).

## 4) Workloads by namespace

## `ai` namespace

### OpenWebUI / vLLM serving

OpenWebUI, LiteLLM, and the two-rank GLM service are live. LibreChat, its
application PVCs, and the old `llama.cpp` workers have been pruned. The
[AI redesign runbook](ai-redesign.md) is the authoritative qualification and
operations record.

- OpenWebUI: two replicas on distinct Evas, PDB minAvailable 1, Authentik OIDC,
  50Gi CephFS RWX appdata, dedicated database/role on existing pg-ai.
- Dedicated three-node Valkey AI/Sentinel and the existing Qdrant storage tier.
- LiteLLM: the existing two-replica `llm-gateway` endpoint and master key remain.
- GLM-5.3-Flash EXL3 with DFlash7: one TP2 vLLM service spanning both Sparks
  over RoCE, prioritizing the validated 131,072-token context geometry.
- Qwen3-Embedding-0.6B and Qwen3-Reranker-0.6B passed real endpoint tests but
  remain scaled to zero because combined unified-memory headroom is tight.
- All inference weights are pinned local-NVMe snapshots. The retired CephFS
  model claim and its approximately 243 GiB subvolume were removed after exact
  CSI identity checks.
- Hybrid BM25 ranking still runs inside OpenWebUI; external FTS needs an adapter.
- On a fresh deployment, the first platform-administrator SSO login is a human step;
  do not admit regular users before it completes.
- Appdata backup is retained as an undeployed opt-in definition, and pg-ai
  object-store backups remain disabled pending the existing backup-target fix.
- Image changes are quiesced before the schema migration hook; unchanged-image
  syncs continue running. See the [migration ordering runbook](../cluster/apps/ai/openwebui/README.md).

## `media` namespace

### ARR ecosystem

- The active qBittorrent-based stack is `arr-stack`.
- All qBittorrent traffic is routed through a colocated Gluetun VPN container.
- The main `arr-stack` pod also includes `sonarr`, `radarr`, `lidarr`, `prowlarr`, `jellyseerr`, `flaresolverr`, and the `pf-sync` helper.
- `arr-stack` is labeled `traffic-tier=bulk-seed`, which makes it subject to `egress-qos`.
- The Servarr and Jellyseerr databases live on shared `pg-media`.
- Media files are mounted from host path `/NAS`.
- qBittorrent temp data also uses host path `/var/lib/qbit-temp`.

### Jellyfin

- Runs as a dedicated deployment with a Ceph-backed config PVC.
- Uses host media paths and has `/dev/dri` mounted, but intentionally does not
  request Kubernetes GPU resources today. Radeon 890M / GFX1150 acceleration
  has caused node-level GPU hangs that require a reboot, so Jellyfin is kept
  operationally CPU-first until safer GPU hardware is available.
- Exposed by both ingress (`jellyfin.rcrumana.xyz`) and direct MetalLB IP `192.168.1.233`.

### Plex

- Runs as a dedicated deployment with a Ceph-backed config PVC.
- Uses host media paths and `/dev/dri` for hardware acceleration.
- Exposed by both ingress (`plex.rcrumana.xyz`) and direct MetalLB IP `192.168.1.232`.

### Immich

- Split into `immich-server` and `immich-machine-learning` deployments.
- `immich-server` uses shared `pg-media` and `valkey-queue`.
- `immich-server` has `/dev/dri` mounted, but no Immich component requests
  `amd.com/gpu`.
- `immich-machine-learning` runs CPU-only today. ROCm/GFX1150 acceleration is
  intentionally avoided because it has caused stuck GPU processes that survive
  container termination and require node reboots.
- Persistent storage is:
- `immich-photos-critical` at `1Ti`
- `immich-ml-cache-critical` at `64Gi`
- Immich is exposed by both ingress (`immich.rcrumana.xyz`) and direct MetalLB IP `192.168.1.234`.

## `productivity` namespace

### Nextcloud

- Deployed through the community Helm chart with custom values.
- Uses shared `pg-productivity` and shared `valkey-cache`.
- Main app data lives on the `nextcloud-appdata` Ceph block PVC.
- External access is through `nextcloud.rcrumana.xyz`.
- Collabora is deployed separately and integrated with it.

### Collabora

- Runs as a standalone deployment exposed at `collabora.rcrumana.xyz`.
- Configured for TLS termination at ingress and trusted WOPI integration with Nextcloud.
- Browser editor traffic is public/direct; administration and metrics paths remain limited to LAN and Headscale.

### UniFi OS Server

- Replaced the older UniFi controller layout with the `lemker/unifi-os-server` image.
- Runs as a privileged `Recreate` deployment with several Ceph-backed PVCs for persistent data, logs, MongoDB data, UniFi data, and RabbitMQ SSL material.
- The web UI is exposed through restricted ingress at `unifi.rcrumana.xyz`.
- Native LAN ports are exposed through MetalLB at `192.168.1.235`.

### Uptime Kuma

- Single deployment with a Ceph-backed data PVC.
- Exposed through restricted ingress at `uptime.rcrumana.xyz`.

### Vaultwarden

- Single deployment with a small Ceph-backed `/data` PVC.
- Uses shared PostgreSQL rather than SQLite.
- Exposed through restricted ingress at `vault.rcrumana.xyz`.

### Whiteboard

- Stateless single deployment of the official Nextcloud Whiteboard collaboration server.
- Nextcloud and the backend share a Vault-backed JWT secret; boards remain stored by Nextcloud rather than the WebSocket server.
- Browser WebSocket traffic is public/direct at `whiteboard.rcrumana.xyz`; sessions require Nextcloud-issued JWTs, while Cilium and Linkerd constrain backend callers.

### Elasticsearch

- Single-node Elasticsearch deployment with a Ceph-backed data PVC.
- Currently used as the Nextcloud search backend.
- ClusterIP only, no direct ingress.

## `other` namespace

### Headscale

- Headscale API and UI are separate deployments.
- The API uses shared `pg-other` for PostgreSQL.
- A Ceph-backed PVC stores local Headscale state such as keys and policy files.
- The API is published at `headscale.rcrumana.xyz`.
- The UI is published on the same host under `/web` with a restricted ingress policy.
- The Tailnet base domain is `tail.rcrumana.xyz`.

### Hypermind

- Single deployment published at `hypermind.rcrumana.xyz`.
- Uses `hostNetwork: true` because the upstream service expects direct host networking for its P2P behavior.

### OPNsense bridge

- `opnsense-https` fronts the router UI/API at `192.168.1.1:4443`.
- It is exposed through restricted ingress.

## `web` namespace

### Portfolio sites

- `portfolio` and `portfolio-staging` are separate 3-replica deployments.
- Both pull first-party images from Harbor's `apps-private` project.
- Ingress hostnames are:
- Production: `rcrumana.xyz`
- Staging: `staging.rcrumana.xyz`
- HAProxy rewrite annotations handle `.html` path normalization for the static site layout.

## 5) How the major pieces connect

- Argo CD continuously syncs platform and application definitions from this repo.
- Vault stores secret authority and External Secrets materializes runtime `Secret` objects where apps need them.
- Vault network clients use verified HTTPS; loopback HTTP is retained only for pod-local recovery. See the [November hardening record](cluster-hardening-2026-11-11.md) for rollout evidence, Radar triage, and pending host work.
- Harbor sits in front of more and more runtime image pulls and OCI chart sources.
- cert-manager issues the TLS material used by HAProxy ingresses and Harbor.
- MetalLB provides LAN IPs for HAProxy plus the directly exposed media and UniFi services.
- Rook/Ceph provides almost all persistent storage through the critical and
  app-replicated RBD classes plus the bulk and replicated CephFS classes.
- Snapshot Controller and VolSync definitions are retained but paused, and CNPG object-store backups are disabled pending a replacement target.
- The emergency dump workflow gives a second operational recovery path for selected workloads.
- CNPG provides shared relational storage, Valkey provides cache or queue
  storage, and Qdrant provides the authenticated vector-search tier.
- The AI path is: OpenWebUI -> PostgreSQL / Valkey / Qdrant and LiteLLM -> the
  two-rank GLM vLLM service. Optional Qwen RAG inference is currently parked.
- The main media path is: Servarr / Jellyseerr / Prowlarr -> qBittorrent through Gluetun -> `/NAS` libraries -> Jellyfin or Plex playback.

## 6) Quick namespace index

- `argocd`: Argo CD controllers and `Application` objects.
- `cert-manager`: cert-manager controller, webhook, and cainjector.
- `cnpg-system`: CloudNativePG operator.
- `kube-system`: core Kubernetes components, AMD GPU device plugin, metrics-server, and snapshot controller.
- `metallb-system`: MetalLB controllers, speakers, and shared pull-secret plumbing.
- `ingress-haproxy`: HAProxy ingress controller and default wildcard certificate.
- `service-mesh`: Linkerd control plane, CNI, and viz.
- `rook-ceph`: Ceph cluster, CSI drivers, toolbox, and dashboard.
- `security`: Vault and External Secrets.
- `backup`: VolSync controller and replication-source app.
- `databases`: shared PostgreSQL clusters, Valkey releases, and Qdrant.
- `harbor`: Harbor registry components.
- `automation`: Renovate CronJob and related secrets.
- `monitoring`: kube-prometheus-stack, Grafana, and dashboard provisioning.
- `search`: shared OpenSearch log cluster, Data Prepper, and Fluent Bit.
- `scheduling`: VPA components and descheduler.
- `ai`: live OpenWebUI, LiteLLM, and two-Spark GLM vLLM services; see the
  redesign qualification record.
- `media`: ARR stacks, Jellyfin, Plex, and Immich.
- `productivity`: Nextcloud, Collabora, UniFi OS Server, Uptime Kuma, Vaultwarden, Whiteboard, and Elasticsearch.
- `other`: Headscale, Hypermind, and the OPNsense service bridge.
- `web`: portfolio production and staging.
- Reserved placeholders declared in repo: `ingress` and `networking`.

## Appendix A: Ingress routing map

| Hostname | Path | Namespace | Ingress | Class | Backend service:port |
|---|---|---|---|---|---|
| `argocd.rcrumana.xyz` | `/` | `argocd` | `argocd` | `haproxy-restricted` | `argocd-server:80` |
| `ceph.rcrumana.xyz` | `/` | `rook-ceph` | `ceph-dashboard` | `haproxy-restricted` | `rook-ceph-mgr-dashboard:8443` |
| `chat.rcrumana.xyz` | `/` | `ai` | `openwebui` | `haproxy` | `openwebui:80` |
| `collabora.rcrumana.xyz` | `/` | `productivity` | `collabora` | `haproxy` | `collabora:9980` |
| `grafana.rcrumana.xyz` | `/` | `monitoring` | `grafana` | `haproxy-restricted` | `kube-prometheus-stack-grafana:80` |
| `harbor.rcrumana.xyz` | `/` | `harbor` | `harbor` | `haproxy` | `harbor-portal:80`, plus `harbor-core:80` for API and registry paths |
| `headscale.rcrumana.xyz` | `/` | `other` | `headscale-api` | `haproxy` | `headscale:80` |
| `headscale.rcrumana.xyz` | `/web` | `other` | `headscale-ui` | `haproxy-restricted` | `headscale-ui:80` |
| `hypermind.rcrumana.xyz` | `/` | `other` | `hypermind` | `haproxy-restricted` | `hypermind:80` |
| `immich.rcrumana.xyz` | `/` | `media` | `immich` | `haproxy-restricted` | `immich-server:2283` |
| `jellyfin.rcrumana.xyz` | `/` | `media` | `jellyfin` | `haproxy` | `jellyfin:8096` |
| `jellyseerr.rcrumana.xyz` | `/` | `media` | `jellyseerr` | `haproxy-restricted` | `jellyseerr:80` |
| `lidarr.rcrumana.xyz` | `/` | `media` | `lidarr` | `haproxy-restricted` | `lidarr:80` |
| `nextcloud.rcrumana.xyz` | `/` | `productivity` | `nextcloud` | `haproxy` | `nextcloud:8080` |
| `plex.rcrumana.xyz` | `/` | `media` | `plex` | `haproxy-restricted` | `plex:32400` |
| `prowlarr.rcrumana.xyz` | `/` | `media` | `prowlarr` | `haproxy-restricted` | `prowlarr:80` |
| `qbit.rcrumana.xyz` | `/` | `media` | `qbit` | `haproxy-restricted` | `qbit:80` |
| `radarr.rcrumana.xyz` | `/` | `media` | `radarr` | `haproxy-restricted` | `radarr:80` |
| `rcrumana.xyz` | `/` | `web` | `portfolio` | `haproxy` | `portfolio:80` |
| `router.rcrumana.xyz` | `/` | `other` | `opnsense-proxy` | `haproxy-restricted` | `opnsense-https:4443` |
| `sonarr.rcrumana.xyz` | `/` | `media` | `sonarr` | `haproxy-restricted` | `sonarr:80` |
| `staging.rcrumana.xyz` | `/` | `web` | `portfolio-staging` | `haproxy` | `portfolio-staging:80` |
| `unifi.rcrumana.xyz` | `/` | `productivity` | `unifi` | `haproxy-restricted` | `unifi-os-server-ui:11443` |
| `uptime.rcrumana.xyz` | `/` | `productivity` | `uptime-kuma` | `haproxy-restricted` | `uptime-kuma:80` |
| `vault.rcrumana.xyz` | `/` | `productivity` | `vaultwarden` | `haproxy-restricted` | `vaultwarden:80` |
| `whiteboard.rcrumana.xyz` | `/` | `productivity` | `whiteboard` | `haproxy` | `whiteboard:80` |

## Appendix B: Direct `LoadBalancer` services (LAN IP map)

| Namespace | Service | External IP | Ports |
|---|---|---|---|
| `ingress-haproxy` | `haproxy-ingress` | `192.168.1.230` | `80/TCP`, `443/TCP` |
| `media` | `plex` | `192.168.1.232` | `32400/TCP` |
| `media` | `jellyfin` | `192.168.1.233` | `8096/TCP`, `8920/TCP`, `7359/UDP` |
| `media` | `immich-server` | `192.168.1.234` | `2283/TCP` |
| `productivity` | `unifi-os-server-tcp` | `192.168.1.235` | `11443/TCP`, `5005/TCP`, `5671/TCP`, `6789/TCP`, `8080/TCP`, `8443/TCP`, `8843/TCP`, `8444/TCP`, `8880/TCP`, `8881/TCP`, `8882/TCP`, `9543/TCP`, `11084/TCP` |
| `productivity` | `unifi-os-server-udp` | `192.168.1.235` | `3478/UDP`, `5514/UDP`, `10001/UDP`, `10003/UDP` |
| `development` | `gitea-ssh-external` | `192.168.1.237` | `22/TCP` |

## Appendix C: External service bridges

| Namespace | Service | External target | Purpose |
|---|---|---|---|
| `other` | `opnsense-https` | `192.168.1.1:4443` | Reverse-proxied access path to OPNsense. |
