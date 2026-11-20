# Operations

This is a live cluster. Persistent Kubernetes changes go through this repository,
Gitea and Argo CD. Persistent Eva changes go through the node repository and NixOS.
Use `kubectl`, Radar and SSH for read-only investigation and explicitly scoped
temporary maintenance; remove temporary changes when their purpose is complete.
Do not use permanent imperative apply/edit/patch/delete or Helm changes as the
normal deployment path.

## Making a change

1. Check upstream and local work before editing. Preserve unrelated staged,
   unstaged and untracked work. Work from the current authoritative branch.
2. Find the owning Application and its Kustomize/Helm source. Follow resource
   references before deleting anything. Names such as `legacy`, `migration` and
   `bootstrap` do not prove a resource is unused.
3. Render the changed roots, inspect their diff and run relevant existing checks.
   Helm-backed roots need Helm-enabled rendering. Check image/chart availability
   and architecture before changing versions; [delivery](delivery.md) covers
   artifact promotion.
4. Commit and push the reviewed change. Let Argo reconcile, then inspect sync,
   workload readiness and the actual behavior the change affects.
5. Retire completed temporary code/resources through the same ownership path.
   Remove task scratch and keep the working tree free of generated reports.

An Application can be Healthy while its users still cannot log in or its restore
path is broken. Verify the affected workflow. A Git revert restores configuration;
it does not undo a database migration or restore application data.

Cross-Application sync waves are not a transactional ordering mechanism. For
changes that require a verified intermediate state, publish separate revisions and
wait between them. Examples include identity before protected routes, a verified
offline copy before starting its consumer, and shared API decryption capability
before encrypted writes.

## Diagnosis

Start with the affected Application, workload and its dependencies. Useful
read-only overview commands are:

```sh
kubectl get nodes -o wide
kubectl -n argocd get applications
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
kubectl get events -A --field-selector=type=Warning
kubectl --server=https://k8s-api.lab.home:6443 get --raw=/readyz
```

Use Radar or targeted resource, event and log reads to narrow a failure. Keep
Secret values, broad credential-bearing exports and private logs out of shared
output. Store a necessary diagnostic capture outside the checkout and remove it
after use; it is not a new maintained document.

## Placement and resource changes

All four Evas accept general applications under the storage-plane label. Eva 1–3
also carry the control-plane role; Eva 4 must not receive control-plane static
pods. Keep local-disk Ceph daemon placement under Rook's control. GPU services keep
their explicit Spark placement; Spark utilization must not drive Eva balancing.

Quorum systems need replica separation and one disruption at a time. Replicated
applications need readiness and appropriate PDBs. A deliberate singleton can
interrupt during maintenance; adding a PDB does not make it highly available.
CNPG primary PDBs intentionally prevent ordinary eviction: use the operator's
switchover path and confirm replicas recover before advancing.

VPA is limited to reviewed, bounded `InPlace`/`RequestsOnly` policies; other VPAs
remain `Off`. The updater has no pod eviction/delete permission. Keep limits,
fixed heaps, proxy resources and GPU unified memory under separate review. A
request change affects scheduler accounting, not the application's RAM use.
Eva kubelets retain host zram with Kubernetes pod swap set to `NoSwap`.

Scheduling admission uses reserved memory even when current usage is low. Include
restartable init sidecars when calculating a pod's request: atelet reserves
512 MiB across its main container and object-store plugin. Argo CD's smaller
components have individually sized requests with burst limits retained; review
historical peaks before changing them. OSD reservations need a separate Ceph
capacity review that includes recovery and scrub, rather than sizing from idle
usage. Preserve request headroom for replacement DaemonSet pods on every Eva.

The [descheduler](../cluster/platform/scheduling/descheduler/values.yaml) samples
only the four Evas and can evict at most two pods per run. Its allowlist is limited
to reviewed stateless Homepage, portfolio and Huly frontend workloads with PDBs, sufficient age and
replicas; PVC workloads are excluded. Do not broaden it to chase equal utilization.
Before increasing reservations, inspect request packing, actual memory, bursts
and the remaining hosts' capacity after a failure. Host/control-plane reservation
switches remain deferred pending a capacity review.

## Host, Kubernetes and CNI maintenance

Have independent recovery material and verified current data/etcd snapshots before
control-plane or storage maintenance. Maintain one host at a time, preserving
PDBs and quorum. Before advancing, require healthy API/etcd, Cilium and its Envoy,
CSI registration, DNS/service access, a real PVC-backed workload, Ceph health,
three Vault voters and recovered PostgreSQL instances.

Kubeadm source must retain Secretbox encryption, audit mounts and metrics TLS
settings through upgrades. Follow the node repository's hardening procedure for
new control planes and key changes; losing an encryption key can make an otherwise
valid etcd snapshot unusable.

Cilium is a bootstrap Helm release in `kube-system`. The
[dependency catalog](../dependencies/renovate-manual-tracks.yaml) records its
chart version under `ciliumBootstrapChart`. The
[canonical values](../cluster/platform/base/networking/cilium/values.yaml)
preserve native routing, DSR, pod CIDRs, one-at-a-time agent updates and the
Linkerd CNI chain.

For a patch upgrade, check the Kubernetes compatibility matrix and record the
current Helm revision. Compare `helm get values cilium -n kube-system` with
the canonical values, verify the chart archive against the official Helm index,
and render the chart. With Helm 4, use the verified local archive during the
maintenance window:

```sh
helm upgrade cilium "$CILIUM_CHART_ARCHIVE" -n kube-system \
  -f cluster/platform/base/networking/cilium/values.yaml \
  --wait --rollback-on-failure --timeout 15m
```

Check agent and Envoy readiness on every node, operator availability and
`cilium-dbg status --brief` on each agent. Verify DNS and service routing from
a workload, a public application and a PVC-backed read. Hubble depends on
cert-manager, issuer trust and relay-to-agent connectivity. If a rollout fails,
check the Helm release history and the previous revision's daemon readiness
before retrying. Record the deployed version in the dependency catalog.

## Repository rules

- First-party explanatory docs live only in `docs/`; root `README.md` is the
  navigation exception. Maintain the existing subsystem guides. Add a guide only
  when there is a distinct durable operating need.
- Keep recovery procedures, non-obvious dependencies, external prerequisites and
  important operating constraints. Do not copy YAML into an explanation unless it
  clarifies a decision an operator must make.
- Do not create a report for every issue or merge request. Raw receipts, benchmark
  output, dated status updates, completed implementation plans and routine change
  narratives do not belong in Git. Put validation in the merge request and current
  unfinished work in its issue. Git history is the archive; do not add an archive
  folder to preserve obsolete docs.
- Keep reusable runtime, build, validation, bootstrap and recovery tools with their
  necessary tests. Delete completed one-shot tools after their MR; first confirm
  that manifests, installed services, builds and other tools no longer consume them.
- Write disposable output to external temporary storage. Clean task-owned scratch,
  `.tmp` and artifacts after each MR. Do not commit caches, generated logs or test
  transcripts. Never blanket-delete unrelated user work, retained application data,
  independent recovery sets or backup snapshots as repository cleanup.
- Preserve licenses, notices and executable Helm templates as source/legal metadata.
  Vendored explanatory prose is subject to the same docs placement rule; summarize
  necessary provenance and local patches in the maintained guide.

Run `python3 scripts/check-repository.py` before submitting a change to check the
maintained guide set, local links and tracked scratch paths. Review new source
files for disposable reports and one-shot code as part of the change review.
