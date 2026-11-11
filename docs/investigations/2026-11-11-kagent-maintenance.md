# Kubernetes 1.37.2 and kagent maintenance

The owner opened a new twelve-hour window on 2026-11-11 at approximately 03:05 UTC
(2026-11-10 19:05 PST), with service interruptions and SSH node upgrades/reboots
authorized. Use **15:05 UTC / 07:05 PST** as the conservative cutoff and reserve
recovery time. Temporary kubectl maintenance actions, including cordon/drain,
are now explicitly permitted and must be undone. Permanent desired-state changes
remain in the authoritative repositories and GitOps.

Baseline: all six nodes Ready at 1.36.6; every Argo Application Synced/Healthy;
Ceph HEALTH_OK, 409 active+clean PGs, 15/15 OSDs up/in, no remapping; all three
etcd members healthy at 3.6.16; all five CNPG clusters have three ready instances.
Storage maintenance and retirement are recorded in the existing storage runbook.

The reviewed target is Kubernetes 1.37.2, etcd 3.7.0-0, and the existing CoreDNS
1.14.6 pin. Enable only certificates.k8s.io/v1beta1=true for Substrate's pinned
clients, alongside the default GA API. The shared kube-system GitOps Application
now owns the kubeadm desired ClusterConfiguration. This changes the configuration
used for explicit SSH/kubeadm upgrades; it does not restart a control plane itself.
Stage/upgrade the three API servers before activating any 1.37 kubelet. Verify
readyz and an authenticated node GET on each direct API server before advancing,
including after kubelet restarts; do not ignore an unresolved authorization error.

Candidate NixOS profiles preserve the running 7.3.1 kernel and existing containerd
configuration. The node source is the reviewed cluster-node Kubernetes overlay;
source changes are committed before profiles are activated. Temporary independent
etcd/Vault/config copies are encrypted on this workstation, outside Ceph, and will
be removed after verified completion. Pre-existing recovery material stays intact.

Implementation and acceptance results will be appended as phases complete.

Pre-upgrade recovery verification completed: a native etcd 3.6.16 snapshot
(revision 189406909, 5,010 keys, approximately 211 MB) was encrypted on the PC;
`etcdutl` 3.6.16 successfully restored it into an isolated temporary local
directory, which was then removed. Vault's native Raft snapshot checksum list
was verified, and its three voting members showed one leader. Encrypted Vault
recovery metadata and all four Eva Kubernetes/CNI/kubelet configuration archives
were also created. The Vault active Service returned a standby redirect because
of a stale active label, so the snapshot used a loopback-only tunnel directly to
the verified Raft leader; no Vault configuration or membership was changed.

All three control planes completed the 1.37.2/etcd 3.7.0 upgrade before any
kubelet was advanced. Each direct API endpoint passed three consecutive readyz
and authenticated node-GET samples. A graceful restart of the old local API
container released stalled mirror-pod operations during each local etcd
replacement; no credential or RBAC changes were needed. The temporary startup
Node-authorizer/cache errors settled before the next host was touched.

The create-only credential Job completed on Eva 4. It initialized only the four
declared kagent KV records (PKI, PostgreSQL, model client key, OIDC/cookie keys),
validated the signing pools, and did not replace any existing credential. The
temporary bootstrap input Secret was deleted; the bootstrap Application is being
retired through GitOps to remove its completed Pod and mounted input volume.

Kubelet maintenance drains movable workloads through normal PDBs. Disk-bound
OSDs, monitors and MDS Pods remain running for the short kubelet-only update:
the kernel and containerd are unchanged, and no host reboot is required for this
package change. Kubernetes static Pods and DaemonSets also remain managed by
their normal lifecycle. CNPG automatically switched Eva 1's primaries to other
hosts after cordon; all five clusters returned to three ready replicas.

All four Eva Nix profiles and both Spark package sets now report Kubernetes
1.37.2. Spark upgrades preserved LimitedSwap, the running kernel, NVIDIA driver,
and containerd configuration, and re-held all three Kubernetes packages. Both
Sparks expose three GPU sharing slots after kubelet restart. Final readiness and
application checks continue after uncordon; no reboot was needed.

The kagent database/schema bootstrap and four sandbox asset uploads completed.
A live TLS probe negotiated TLS 1.3, rejected an unrelated CA and wrong hostname,
and verified that the kagent runtime role cannot access the Substrate schema or
create objects. The one-time credential bootstrap was fully retired and its
transient input Secret deleted. All standing backup schedules remain paused.

The owner also requested cleanup of legacy hostname placements. The separate
workload placement audit records Plex/ARR migration and its verification.

Gateway API adoption preflight: all four existing route/class/gateway specs passed
the official v1.5.1 JSON schemas; every current storedVersion is retained in the
new CRDs. API-server dry-run with explicit field ownership passed for all eight
CRDs and both safe-upgrade admission resources. Legacy TCPRoute CRDs remain
untouched. The standard bundle is now independently owned through GitOps.

Production Linkerd checks passed with CNI namespace explicitly set to service-mesh.
The GitOps fixture exercised all six hosts: service and direct-Pod requests passed
for the allowed mTLS service account; wrong service account, plaintext and forged
identity header requests were denied; invalid ServiceProfile admission was denied.
Proxy/viz checks passed. Public receipts are in `2026-11-11-kagent/`.

Both Substrate API replicas completed migrations with the public CNPG CA and
bounded connection pools. The certificate controller, IdP, router, egress,
credential provider and all four Eva atelets are Ready. The internal kagent
controller and two native workers are Ready on separate Eva hosts. The optional
self-MCP registration is disabled. The frontend has an exact RPC allowlist,
management RBAC is disabled, and NetworkPolicy isolates controller/UI ingress.
No public ingress is enabled yet. The dedicated model boundary passed a real GLM
SSE completion and credential/model/endpoint negative checks. Cilium drop tracing
identified the required Linkerd transport port 4143; its egress rule now permits
that port only to the shared model gateway Pods.

The completed database-admin bootstrap Job, SQL ConfigMaps and temporary ESO
record are being retired through GitOps; the retained Database and steady runtime
connection Secrets remain. Tested mesh fixtures and completed probe/asset Jobs
will be cascaded after their Application finalizers are reconciled.

The admin UI is live at https://agents.rcrumana.xyz behind the qualified OIDC
proxy. Public TLS, Authentik PKCE redirect, unauthenticated API denial and forged
identity denial passed. The owner confirmed login and chat work. Authentik has
one enabled owner-only policy, verified email, a matching confidential-client
secret, and a successful blueprint. Ingress policy admits only kagent/kagent-admin.

Native qualification completed an exact PLATFORM_OK GLM A2A artifact, a second
turn after worker replacement, and durable sandbox restore from eva-3 onto a new
worker on eva-4 with the sentinel intact. Synthetic Session and Sandbox instances
were deleted. The temporary worker exclusion was reverted in GitOps; two workers
are Ready on separate Evas. The controller verifies existing migrations and no
longer mounts the database owner connection string.

The assistant and SRE incident commander are Ready. The SRE completed a live
cluster_overview + storage_health conversation. Tool output now identifies
resource namespaces explicitly. The cluster tools passed live metrics/events/
storage reads and direct subresource denial checks: no Secrets, ConfigMaps,
pod logs, exec, node proxy, token creation or writes. Unrelated Pod access to the
controller and UI was denied. Completed mesh, TLS probe and upload Applications
were retired through GitOps. Researcher, independent database restore and further
account/memory qualification remain in progress; unattended operation stays off.
