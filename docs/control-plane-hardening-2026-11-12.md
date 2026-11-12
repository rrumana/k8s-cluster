# Control-plane hardening execution — November 11–12, 2026

The owner reviewed the preparation and authorized merging and initiating the
hardening. The `cluster-node` review branch at `3e9bd74` was fast-forwarded into
`master`, followed by sequential, source-backed NixOS deployments to Eva 1–3.
Kubernetes resources were committed to Gitea `main` and reconciled by Argo.
No mutating kubectl commands were used. Both original dirty checkouts were
preserved, and concurrent kagent changes were retained when rebasing.

## Enabled behavior

| Change | Evidence |
| --- | --- |
| API Secretbox encryption | Identical recovery key on all three nodes; active API encryption configuration hashes match their provider files. All 280 current Secret records have the `k8s:enc:secretbox:v1:20261111:` prefix; zero remain plaintext. |
| Existing Secret rewrite | Guarded Job completed 280 unchanged-value updates in seven seconds; each API server subsequently read all Secrets. Its temporary Application, Job, ServiceAccount and cluster permissions were removed. |
| Metadata audit logging | Latest 100 local events per node checked for Metadata level and absent request/response bodies. Local files have bounded rotation. |
| Audit forwarding | Fresh OpenSearch audit events from Eva 1–3, with observed delivery ages of 12–25 seconds; bodies and free-form annotations absent. Writes and all Secret accesses are forwarded, while other reads stay in the local log. |
| Verified metrics | Scheduler, controller and etcd targets on each node: nine UP targets. Prometheus verifies the Kubernetes CA and IP SANs. Anonymous access denied; valid unprivileged proxy access denied; Prometheus allowed. |
| Upgrade persistence | Bootstrap and GitOps kubeadm configurations preserve encryption/audit flags and metrics TLS mounts; both validated with kubeadm 1.37.2. |

Encryption ordering was deliberate: Identity-first/decryption-capable providers
on every API server before enabling Secretbox-first writes on any server. The
Secret rewrite ran only after every server had loaded the encryption provider.
It guarded UID/resourceVersion, retried conflicts using freshly read values,
verified unchanged Secret content and never logged values. Archived inactive
source is in `cluster/platform/maintenance/2026-11-secret-encryption`.

Encryption covers current Secret values. Historical etcd revisions, older
snapshots and other Kubernetes resource types are outside that claim. Keep old
keys for snapshots encrypted with them; do not disable the module or discard
the provider while encrypted records exist.

The metrics proxy is a three-pod DaemonSet in `monitoring`, exposing only etcd
metrics from node loopback behind bearer authentication. It uses the mirrored,
digest-pinned kube-rbac-proxy v0.23.1 image and mounts only serving leaf TLS
material. It does not receive the Kubernetes CA signing key or etcd/admin client
keys. Host firewall access to 10257/10259/12381 is limited to the pod CIDR.
Source is in `cluster/platform/observability/monitoring/control-plane` and
`cluster/platform/observability/monitoring/values.yaml`.

Fluent Bit tails `/var/log/kubernetes/audit/audit.log` with a persistent cursor
and filesystem buffer, then sends `stream=kubernetes-audit` through the existing
Data Prepper pipeline. Native event fields are nested under `kubernetes_audit`,
including `sourceNode`. Filtering and defensive body removal were exercised
with the actual Fluent Bit 5.1.5 binary, including synthetic Secret bodies.
Source is in `cluster/platform/observability/search/fluent-bit-*.yaml`.

## Recovery and deployment record

The independent PC's mode-0700 directory
`~/cluster-migration-state/hardening-20261111` holds the mode-0600 recovery age
identity and plaintext key copy, outside Git. SOPS decryption with that identity
was verified before encrypted writes. Fresh snapshots were structurally checked:

| Snapshot | Revision | Keys | Bytes |
| --- | --- | --- | --- |
| `etcd-pre-rollout-20261112T060017Z.db` | 190779424 | 5464 | 279252992 |
| `etcd-post-encryption-20261112T062941Z.db` | 190805283 | 5928 | 279252992 |

These remain local recovery copies, not remote backups or a successful live
restore test. The external backup target and Watchdog receiver remain pending
as previously agreed.

The first Eva 1 API-server activation exposed a Nix audit-policy symlink whose
target was unavailable in the container. This briefly stopped that API server;
Eva 2/3 and all etcd members remained healthy. Node commit `7451229` materialized
the policy into a regular file before mounting it, added a regression test and
was deployed on all three nodes. Cilium-operator and Nextcloud containers
restarted during that interval and recovered; Nextcloud subsequently returned
HTTP 200. The remaining hosts were advanced only after recovery.

Node commit `60cb0ae` ensures the SSH switch helper explicitly reconciles the
hardening oneshot after SOPS changes instead of waiting for its daily timer.
No nodes were rebooted and neither kubelet nor etcd was restarted. Kubernetes
remains 1.37.2; etcd remains 3.7.0-0. Eva 4 and the Sparks were unchanged by
this deployment. Host/component reservation switches remain disabled, honoring
the owner's decision to defer them without a capacity review.

The [node operations guide](https://git.rcrumana.xyz/rcrumana/cluster-node/src/branch/master/docs/control-plane-hardening.md)
documents future deployment, new-control-plane preparation, key retention and
the required transition order for rotation or returning to plaintext.

## Validation and remaining observations

Six focused node tests, four Secret-rewrite tests, the native Fluent Bit filter
test, kubeadm validation, changed Kustomize/Helm renders and Renovate coverage
checks passed. Live verification additionally checked actual encryption state,
metrics authorization/TLS, ingestion and cleanup of temporary permissions.

The final health sample at approximately 06:41 UTC on November 12 showed six
Ready nodes, three healthy etcd members with no reported errors, five PostgreSQL
clusters with three Ready instances each, Ceph HEALTH_OK, three Ready Vault
peers, a Ready Vault ClusterSecretStore, and all 99 Argo Applications
Synced/Healthy. Radar reported only the five intentional primary PDB warnings
and Rook's existing duplicate `POD_NAME` warning.

Fluent Bit still reports connection/retry warnings. A read-only OpenSearch
query found at least 10,000 such messages before the audit-forwarding deployment,
so this is a pre-existing logging-pipeline follow-up. The final five-minute
sample showed zero output errors or dropped records, about 143 records/second
successfully processed, and fresh audit delivery on every control plane. This
does not prove durable delivery beyond existing bounded buffers during outages;
connection concurrency and old buffered chunks were left unchanged.
