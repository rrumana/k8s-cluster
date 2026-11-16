# Architecture

The cluster combines four converged Eva hosts and two dedicated Spark GPU workers.
The Eva control plane is also an application and storage pool; its historical
`homelab.rcrumana.xyz/node-plane=storage` label does not mean storage-only.

| Host | Address | Responsibility |
| --- | --- | --- |
| `eva-1` | `192.168.1.16` | NixOS; control plane, Ceph and general applications |
| `eva-2` | `192.168.1.17` | NixOS; control plane, Ceph and general applications |
| `eva-3` | `192.168.1.18` | NixOS; control plane, Ceph and general applications |
| `eva-4` | `192.168.1.21` | NixOS; Ceph and general applications; no control plane |
| `spark-1` | `192.168.1.19` | ARM64 NVIDIA GB10 accelerator worker |
| `spark-2` | `192.168.1.20` | ARM64 NVIDIA GB10 accelerator worker |

Eva hosts have 64 GiB RAM and 10 Gb LAN links. Each Spark has 128 GB unified
memory, local model storage and a private high-speed peer link. GPU workloads
must explicitly select and tolerate the accelerator pool. General applications
can use all four Evas. See [operations](operations.md) for placement and maintenance.

## Ownership

The [root Application](../cluster/bootstrap/root-application/root-app.yaml) reads
Gitea `main` and reconciles [child Applications](../cluster/platform/gitops/argocd).
Automated prune and self-heal are normal: persistent imperative edits can be
overwritten. GitHub is a downstream mirror, not another write authority.

| Source | Owns |
| --- | --- |
| This repository | Kubernetes platform, workloads, desired node labels and bootstrap definitions |
| [nixos-machines](https://git.rcrumana.xyz/rcrumana/nixos-machines) | Eva operating systems, host firewall, containerd, CNI seed files and control-plane hardening |
| Spark bootstrap/upgrade tools in `scripts/` | Source-backed package and runtime preparation for the non-NixOS workers |
| External infrastructure | OPNsense routing/firewall, split DNS, Cloudflare DNS, SMTP, physical networks and independent recovery media |

Kubeadm owns control-plane static pods. Kube-vip static manifests and initial
Cilium/Argo installation are bootstrap responsibilities; they are not ordinary
workload Applications. Argo subsequently manages its own installation with pruning
disabled for that Application. Host and kubeadm changes must preserve the same
settings in [bootstrap](../cluster/bootstrap/kubeadm-config.yaml) and the
[managed kubeadm configuration](../cluster/platform/base/kube-system/shared/kubeadm-config.yaml).

## Network paths

```mermaid
flowchart LR
    clients["API clients"] -->|"HTTPS 6443"| vip["kube-vip: 192.168.1.11<br/>k8s-api.lab.home"]
    vip --> api["API servers<br/>Eva 1–3"]
    internet["Internet / Cloudflare"] -->|"OPNsense TCP 80/443"| ingress["HAProxy ingress<br/>MetalLB: 192.168.1.230"]
    private["LAN / Headscale"] -->|"HTTPS"| ingress
    ingress -->|"Access policy + Service routing"| apps["Application workloads<br/>Eva + Spark pools"]
    apps -->|"State"| data["PostgreSQL / Valkey / Qdrant<br/>Ceph storage"]
```

Arrows show traffic paths. The API and application ingress use separate VIPs;
Cilium provides workload networking underneath the application paths.

- API clients use `https://k8s-api.lab.home:6443`, resolving to kube-vip
  `192.168.1.11`. Use the DNS name for certificate validation. Each control-plane
  kube-vip instance reaches its local API through a dedicated kubeconfig, avoiding
  a dependency on the VIP it elects.
- [Cilium](../cluster/platform/base/networking/cilium/values.yaml) provides native
  routing, Kubernetes IPAM, BPF masquerading and kube-proxy replacement. Pod and
  Service CIDRs are `10.44.0.0/16` and `10.45.0.0/16`. DSR service forwarding and the
  Cilium/Linkerd CNI chain are deliberate configuration.
  The [Eva 4 IPv6 egress canary](cilium-ipv6-egress.md) uses a per-node override
  and ULA pod range; it preserves the cluster-wide IPv4 configuration.
- [MetalLB](../cluster/platform/base/networking/metallb/config/ip-pool.yaml)
  advertises Service addresses from `192.168.1.230-192.168.1.250` on Eva interfaces.
  The API VIP is separate from that pool.
- HTTP(S) enters [HAProxy](../cluster/platform/ingress/haproxy/values.yaml) at
  `192.168.1.230`. Public direct/Cloudflare and private LAN/Headscale paths have
  different policies; see [security and access](security-access.md).
- Linkerd provides workload mesh identity and policy. Its CNI plugin is chained
  with Cilium; replacing a working CNI conflist can break workload startup.

## Services and data

Ceph supplies block, shared-file and object storage. PostgreSQL, Valkey and Qdrant
provide shared application data services. Vault is the runtime secret authority;
External Secrets projects its values into namespace-local Secrets over verified
TLS. Harbor supplies mirrored images and charts. Prometheus/Grafana and the
Fluent Bit/Data Prepper/OpenSearch pipeline provide observability. Their operating
contracts are in the linked subsystem guides, rather than a duplicate app catalog.

## Bootstrap and external dependencies

A rebuild needs independent source, credentials and data; Git alone cannot restore
application databases, Ceph objects or host-bound recovery credentials. Establish
host networking/DNS and the API first, then Cilium and usable storage, followed by
Vault recovery, secret projection and GitOps/artifact access. Account for the
Gitea/PostgreSQL/Harbor dependencies before relying on those services to recover
themselves. Keep independent recovery copies accessible from the administrator PC.

Hubble's steady-state certificates use cert-manager and the `hubble-ca` Issuer.
During initial bootstrap, use a source-backed temporary Helm certificate mode or
leave Hubble disabled until that Issuer exists. Do not make the first CNI startup
depend on a certificate controller that itself needs the CNI.

External prerequisites include `k8s-api.lab.home` and service split DNS, the OPNsense
WAN policy, Cloudflare DNS-01 credentials and working SMTP for invitations.
Changing these external systems is separate from changing Kubernetes manifests.
Follow [recovery](recovery.md) for the independent material and restoration gates.
