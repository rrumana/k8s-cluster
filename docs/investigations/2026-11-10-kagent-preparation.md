# Deferred kagent rollout: preparation handoff

Updated 2026-11-10 UTC. The owner deferred the live rollout because Ceph's
post-expansion autoscaler churn, full scrub, and rolling trim need more time.
**No production node upgrade, kagent installation, application reconciliation,
Vault write, registry upload, or Ceph change was performed by this rollout.**
The production nodes remained on Kubernetes 1.36.6. Other maintenance work in
`main` belongs to the separate Ceph operation and must be preserved.

## Owner decisions retained

- Target Kubernetes 1.37.2; keep community Linkerd edge-26.11.1. SSH/kubeadm node
  maintenance is authorized. Mutating production kubectl commands remain
  prohibited; application and maintenance desired state must follow GitOps.
- The earlier maintenance deadline was 2026-11-10 07:00 PST. It is historical,
  not authorization for an unattended upgrade after Ceph finishes. Confirm a new
  maintenance window before any live rollout.
- Qualify kagent 1.0.0 final, released after the initial RC plan, with its pinned
  Substrate 1.0.0 dependency and native harness.
- Public, owner-only Authentik-protected **admin UI**, proposed hostname
  `agents.rcrumana.xyz`. Substrate/control-plane services stay internal. Web UI
  only; a personal Slack connection can follow separately.
- Gmail and Google Calendar for `ryan.rumana@gmail.com`, Nextcloud, and read-only
  cluster services are the first integration targets. Reads and draft preparation
  first; exact-action approval for consequential writes. No Drive, reservation
  service, or general computer-use integration yet.
- Conversations and saved reports persist until the owner deletes them. Set
  **`config.sessions.idleTtl: 0s`**: the upstream default deletes idle conversations
  after seven days. Automatic long-term memory has a separate 30-day lifetime.
- No permanent independent backup destination exists. Existing backup schedules
  remain paused. Small temporary recovery copies may use this PC and must be
  removed after verified completion; never remove pre-existing recovery material
  or copy bulk Ceph contents. No production recovery copies were created here.
- Progress as far as qualified phases allow in the next window; restore existing
  services before adding late capabilities. A seven-day soak remains separate.

## Prepared code and artifacts

The cluster rollout branch is `codex/kagent-rollout-20261110`; its worktree is
`/tmp/kagent-rollout-20261110`. It includes the earlier credential/Spark/Linkerd
qualification commits and this preparation. It has **no enabled Argo Application**
for kagent. The owner's original worktree and untracked deployment plan were not
modified. The updated plan on this branch incorporates the decisions above.

The node branch is `codex/k8s-1372-20261110`, commit `48f74b0`, in
`/tmp/cluster-node-kagent-20261110`. It changes the Kubernetes package overlay to
1.37.2 with source NAR hash
`sha256-Bbyu5hMQTSrvr/kDFHlRnfz5RIR7ecBfTFOGTCffn5c=`. All four Eva NixOS
profiles built successfully on the workstation. Candidate kubeadm and kubelet
report 1.37.2. None was copied to or activated on a production node. Local GC
roots preserve the outputs under
`/home/rcrumana/.cache/kagent-rollout-20261110/eva-{1,2,3,4}-system`.
The node repository's normal checkout was untouched.

The cluster branch also updates the future Spark bootstrap package pins to
1.37.2-1.1 / v1.37. Earlier receipts verify signed ARM64 package metadata and
binary execution without replacing the running Spark kubelet.

Six published 1.0.0 charts are vendored under
`cluster/apps/ai/kagent/vendor`; its README records OCI digests and local patches:
Eva placement/tolerations, ordinary atelet priority, a read-only PostgreSQL server
CA mount, and an option to omit the controller's management Role/binding.
Rendering and static safety assertions passed. This is **not** complete production
values, authentication, network policy, or authorization qualification. In
particular, removing the optional management Role alone is insufficient:
reconciliation still needs finalizer/status authority and SandboxTemplate updates.
A frontend API allowlist and live rejection tests remain necessary.

`cluster/apps/ai/kagent/bootstrap` stages a retained dedicated database plus a
bounded, one-time SQL bootstrap Job in the existing `databases` namespace. It
uses the two unchanged upstream setup scripts, separate NOINHERIT logins,
connection limits, verified TLS settings, and only new database/schema objects.
It is not connected to Argo. Dedicated passwords, runtime ExternalSecrets,
migrations, operational cleanup, and live TLS checks remain unimplemented.

`scripts/ai/kagent/generate-pki.py` generates the exact serialized CA/JWT pools
expected by the pinned installer, offline and once. It validates existing files,
checks certificate/key and public-JWKS agreement, and publishes an owner-only
file atomically without replacing keys. Generation and preservation passed with
synthetic test keys. Production keys have not been generated or written to Vault.

## Qualification completed

The prior [Linkerd receipt](2026-11-09-kagent/linkerd137-runtime.json) records 11
passed checks on Kubernetes 1.37.2 using the installed release's exact image
digests: CNI chaining, injection, cross-node traffic, mTLS and denial cases,
webhook rejection, controller/Cilium restarts, and CLI checks. It is local
compatibility evidence; upstream's tagged CI matrix still ends at 1.36.

The current [runtime receipt](2026-11-10-kagent/runtime-summary.json) records a
fresh Kubernetes 1.37.2 / Cilium 1.20.4 lab installation of kagent and Substrate
1.0.0, successful native-harness streaming against a synthetic OpenAI endpoint,
and gVisor sandbox execution with S3 checkpoint/suspend/resume preserving a
workspace sentinel. No real model or personal-account credentials entered the lab.

A release-specific compatibility detail must carry into the next rehearsal:
Kubernetes 1.37 serves certificate APIs at GA `v1` by default, while these tagged
Substrate clients/templates use `v1beta1`. The lab enabled exactly
**`certificates.k8s.io/v1beta1=true`** on the API server. Certificate signing,
Substrate mTLS, and runtime boot then passed. Do not assume the current upstream
installation page's claim of no extra API configuration matches this tagged pair.
The existing live kubeadm ConfigMap has no such override; do not change it until
the upgrade is deliberately scheduled.

Both enabled gVisor asset versions must be mirrored with their original hashes.
The anonymous GCS path stalled in the disposable network; S3-served archives
loaded and verified. Four checked archives (v6/v7, AMD64/ARM64) are cached locally,
not uploaded to production RGW. Cold-resuming a kind VM changes Docker node IPs;
recreate its clusters and derive Cilium's API address afresh. Its external DNS
forwarder also required a lab-only correction. Neither is a production change.

The [database receipt](2026-11-10-kagent/database-setup.json) uses the exact live
PostgreSQL image digest `899d3ed526b659d77935dde0e6bf2d69dbbf17d3d8c6486ca8cfd04bd3c18533`:
upstream setup, pgvector 0.8.6, expected eight-role attributes, same-schema DML,
cross-schema read denial, runtime DDL denial, and NOINHERIT behavior passed.
The wrong-database guard rejects execution against `postgres`. This test used
synthetic data; remote PostgreSQL TLS, runtime migrations, and restore remain gates.

The [upgrade receipt](2026-11-10-kagent/upgrade-summary.json) records the completed
synthetic 1.36.6 → 1.37.2 rehearsal: three API servers upgraded sequentially before
any kubelet activation; all four nodes ended Ready and schedulable, all three etcd
members healthy at 3.7.0, and the synthetic ConfigMap sentinel survived.
**This is not a production pass.** Brief `Forbidden` node/uncordon responses for
`kubernetes-admin` followed control-plane kubelet/static-pod restarts; the test
stopped, and later reruns succeeded without changing credentials or RBAC. That
authorization/readiness convergence needs investigation before production.
A separate fixture assertion also checked the old reported kubelet version too
quickly after restart; the saved script now polls until the new version appears.
Local API requests stalled during etcd replacement, as the Kubernetes upgrade
procedure describes. No restore, CSI/GPU failover, or physical host upgrade was
rehearsed.

## Resume order and outstanding gates

1. Obtain the next window and explicit Ceph maintenance handoff. Recheck PGs,
   scrub/trim results, OSD warnings, all node conditions, application health,
   etcd/Vault/CNPG quorum, PDBs, eligible-node memory, and current repository HEAD.
   Do not infer safe relocation from aggregate reservation totals or change the
   established 8 GiB-per-OSD budgets. Preserve the new memory-alert/Ceph commits.
2. Revalidate release artifacts and credentials without printing secrets. Gitea
   is authoritative, GitHub is a downstream mirror. Existing root recovery data
   at `/home/rcrumana/vault-init.json` is pre-existing and must be preserved.
   Confirm the observed Harbor publisher scope instead of changing its grants.
3. Create small independent temporary etcd/Vault/config recovery copies and
   rehearse the actual recovery procedure. Reconcile Gateway API's actual mixed
   live schema/stored versions to the tested ownership/bundle; avoid blind CRD
   replacement. Qualify CSI, CNPG, and GPU behavior around physical node restarts.
4. Prepare a GitOps maintenance Job with narrowly scoped node scheduling/eviction
   authority, UID/deadline guards, and PDB-respecting behavior. It has **not** been
   implemented. Do not bypass the production mutating-kubectl prohibition. Use
   operator-controlled CNPG primary switchovers when zero-disruption primary
   PDBs require them; never force through quorum or PDB failures.
5. Stage new kubeadm separately from kubelet activation. Upgrade Eva 1, 2, then 3
   API servers sequentially while **all kubelets stay 1.36**. Only after every
   reachable API server is 1.37 may the kubelets advance one host at a time.
   Preserve Spark LimitedSwap kubeadm patches, NVIDIA runtime, containerd,
   networking and inference pair configuration. Etcd 3.6.16 → 3.7.0 is an explicit
   separate component change, not an unnoticed kubeadm default. Kubernetes
   documents API-server request stalls during local etcd replacement; account
   for that when choosing the concrete per-host procedure.
6. Complete custom-CA PostgreSQL TLS tests (including wrong CA/hostname denial),
   migrations/connection budgets and restore; dedicated RGW bucket/quota,
   credential isolation and asset mirror; stable Vault/ESO PKI; bounded workers;
   verified restore on a different worker; safe host mounts/ordinary priority.
7. Implement and test the public Authentik owner boundary and validating proxy,
   every controller/gRPC/SSE/websocket transport, backend bypass denial, and
   missing/expired/forged token rejection. The owner currently logs in through an
   Authentik admin identity with a different email alias from the Google account;
   inspect it again rather than assuming those addresses match. Do not publish
   the chart's default insecure controller mode.
8. Add a dedicated model credential boundary without giving agents LiteLLM's
   shared master key. Verify actual GLM streaming, tool calls, approval,
   cancellation and chat priority. Disable bundled broad kagent tools; enforce
   read-only MCP/RBAC and test mutation attempts. Agent credentials must not
   commit or merge directly to authoritative `main`.
9. Add the assistant/research/SRE fleet, then verified local embeddings/memory,
   account OAuth/app credentials and approvals as time allows. ChatGPT-connected
   Gmail/Calendar credentials cannot be exported into kagent. Separate consent
   remains necessary; Authentik login does not grant provider data access.
10. Restore and check existing services before closing the window, delete only
    temporary recovery copies created for that window, and record actual accepted
    phases. A deployment is not a completed seven-day soak.

The retained local cache and disposable VM contain public release artifacts and
synthetic lab state. They are not a production backup or a recovery destination.

References checked during preparation:
[Kubernetes kubeadm upgrade procedure](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/kubeadm-upgrade/),
[etcd 3.6 → 3.7 upgrade](https://etcd.io/docs/v3.7/upgrades/upgrade_3_7/), and
[kagent installation](https://kagent.dev/docs/kagent/latest/setup/installation/).
Tagged code and observed test behavior take precedence over assumptions from an
unversioned/latest documentation page.

## End-of-preparation state

Both disposable kind clusters and the synthetic standalone PostgreSQL container
were removed after collecting the receipts; the lab VM was shut down. Public
images, verified archives, build outputs, and synthetic diagnostic logs remain in
the protected workstation cache for the next rehearsal. The offline PKI test
output was deleted. No production signing keys, provider credentials, continuous
backup jobs, or scheduled rollout were created.

The preparation branch was rebased onto the current Ceph-maintenance `main`
without editing that branch or the owner's working files. Keep it separate from
live `main` until the next deliberately scheduled rollout and its remaining gates.
