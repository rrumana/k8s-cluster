# k8s-cluster

GitOps configuration for a live, six-node Kubernetes homelab serving family and
friends. Four NixOS Eva hosts provide the control plane, storage and general
applications; two NVIDIA GB10 Spark workers provide GPU compute.

Gitea is the [authoritative repository](https://git.rcrumana.xyz/rcrumana/k8s-cluster).
Argo CD reconciles `main`. Persistent cluster changes belong in code; node changes
belong in the [nixos-machines repository](https://git.rcrumana.xyz/rcrumana/nixos-machines).
Use cluster access for diagnostics and scoped, temporary operations, then clean up
those temporary changes.

| Guide | Use it for |
| --- | --- |
| [Architecture](docs/architecture.md) | Hosts, network topology, ownership and bootstrap dependencies |
| [Operations](docs/operations.md) | Changes, maintenance, placement and repository rules |
| [Recovery](docs/recovery.md) | Vault, encrypted cluster state, recovery gaps and device restores |
| [Security and access](docs/security-access.md) | Exposure, identity, secrets and client enrollment |
| [Storage and backups](docs/storage-backups.md) | Ceph durability, volumes and household backup storage |
| [Data services](docs/data-services.md) | PostgreSQL, Valkey and Qdrant |
| [AI](docs/ai.md) | Inference, OpenWebUI, agents and their operating boundaries |
| [GPT Researcher](docs/gpt-researcher.md) | Standalone upstream research UI, model/search connections and report storage |
| [Media](docs/media.md) | ARR, shared media storage and GPU workloads |
| [Observability](docs/observability.md) | Metrics, logs, audit delivery and alerts |
| [Delivery](docs/delivery.md) | Gitea, Harbor, Renovate and artifact promotion |

`cluster/bootstrap/` contains bootstrap source, `cluster/platform/` contains shared
infrastructure and Argo Applications, and `cluster/apps/` groups applications by
domain. `scripts/` holds maintained operational tools; `dependencies/` holds
dependency metadata. Manifests are the authority for exact versions and settings.

First-party explanatory documentation belongs in `docs/`, with this README as its
index. Update the relevant maintained guide when an operating contract changes.
Per-change reports, raw receipts, completed plans and disposable tools do not
belong in the repository; Git history preserves previous work. The full
[documentation and cleanup rules](docs/operations.md#repository-rules) apply to
human and automated changes.
