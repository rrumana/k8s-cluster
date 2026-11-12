# Source, artifacts and updates

Gitea `rcrumana/k8s-cluster` is authoritative; Argo CD, Renovate and the artifact
promoter use it. GitHub is an outbound public mirror. Keep developer `origin`
on Gitea and any GitHub remote read-only; independent writes create divergent
deployment authorities. Commit and push persistent Kubernetes changes for
Argo reconciliation; node changes belong in the NixOS source repository.

## Gitea dependencies and recovery

Gitea has two rootless replicas, shared retained CephFS repository/object data,
the `gitea` database in `pg-platform`, dedicated Valkey/Sentinel and rebuildable
OpenSearch issue/code indexes. Authentik supplies web sign-in. SSH uses
`ssh.git.rcrumana.xyz:22`; its rootless container server listens on 2222 and
accepts Gitea-managed keys. Filesystem data, database and encryption/JWT keys
are all authoritative recovery requirements.

Vault records under `kv/apps/development/gitea-*` are seeded with `IfNotExists`.
Never regenerate stateful secret/JWT keys casually: encrypted credentials and
tokens depend on them. Restore secrets first, then a matched PostgreSQL and
CephFS recovery point, Authentik access and Gitea, then Valkey/runner state as
needed. Rebuild search indexes afterward. Verify clone, push, LFS, packages,
OIDC, Actions and outbound mirroring. Gitea's VolSync source is paused and CNPG
backups remain held; it must not contain the only copy of important source.

The instance runner is in `ci`, has capacity one, uses rootless DinD, and has
no host mounts or Kubernetes token. Registration uses the instance token at
Vault `kv/apps/development/gitea-actions-runner:token`. Repository build secrets
belong in Gitea Actions secrets. Review workflow changes before giving them
secrets; fork/untrusted contributions require an approval boundary.

## Harbor and reproducible artifacts

Harbor's PostgreSQL database is on `pg-platform`; registry/jobservice/Trivy and
key-value state use retained critical claims. Its chart is vendored in Git so
bootstrap does not depend on Harbor serving its own chart. Exact upstream
bootstrap image digests must be available on Evas before changing Harbor;
ordinary workload mirrors cannot rescue a registry that cannot start itself.

Keep database, registry blobs, private configuration and stable core keys as a
matched recovery set. The historical PC upgrade archive is not an available
recovery source; establish and verify an independent registry archive and database
dump before maintenance. Ceph snapshots alone are not independent. A schema
rollback requires restoring matching data, not just downgrading Harbor images.

Custom images require a reviewed build source and immutable published digest:

| Artifact | Reproducible source / update contract |
| --- | --- |
| TensorFold DeepSeek 4.1 | [Pinned inputs](../scripts/ai/deepseek41/pins.json) and [build wrapper](../scripts/ai/deepseek41/build.sh) preserve recipe, engine, kernel-kit, model and base-image revisions. Keep model preparation and pair-runtime compatibility together; see [ai.md](ai.md). |
| Immich ARM64 CUDA ML | [Dockerfile](../scripts/media/spark/Dockerfile.immich); rebuild with the server, preserve Python/OpenSSL/CUDA compatibility and test real inference. |
| Nextcloud | [Dockerfile](../cluster/apps/productivity/nextcloud/image/Dockerfile) pins the application and OIDC plugin/checksum; rebuild and validate identity flows together. |
| Kagent research runtime | [Build wrapper](../scripts/ai/kagent/build-research-runtime.sh) pins upstream source and applies [local Go code and hook patch](../cluster/apps/ai/kagent/images/research-runtime); preserve the revision and run the research/compaction tests. |

Retain licenses/notices and image source/revision labels. A tag change or
dependency-dashboard update is not a completed private-image rebuild.

Harbor uses native Authentik OIDC for people and retains robot credentials for
registry consumers. Token signing uses the cert-manager-owned
`harbor-token-signing-v2` Secret, selected by `core.secretName`, rather than the
legacy chart-generated key. The private key is mounted with `subPath`: after
certificate renewal, change a `core.podAnnotations` generation in GitOps to reload
it, then verify a real authenticated OCI manifest pull. Do not remove existing
robot accounts or replace pull credentials when changing human login.

Grafana's startup init container and Harbor's post-sync hook link the existing admin
account (ID 1) to the owner's pinned Authentik subject. They insert authentication
metadata only and refuse conflicting identities; passwords, account IDs, roles,
dashboards, projects and robot credentials remain intact. Grafana waits for the
old process to stop before opening SQLite. The bindings are idempotent and must
be reviewed alongside application schema upgrades. Do not enable broad email
matching or recreate an admin account to resolve an SSO collision.
Harbor runs its link after core is healthy so database initialization also works
on a fresh installation.

## Vendored chart provenance

Harbor is sourced from `https://helm.goharbor.io`. Replace its complete vendored
chart when upgrading; changing only `Chart.yaml` leaves templates stale.
Kagent/Substrate charts were imported from the following OCI packages; these
are the upstream package digests **before local patches**:

| Chart / OCI source | Upstream manifest digest |
| --- | --- |
| `ghcr.io/kagent-dev/kagent/helm/kagent` | `sha256:5681c815c5e0ef7b14844bb6826708f25d0139ad4e51768b0cd417f4642623b5` |
| `ghcr.io/kagent-dev/kagent/helm/kagent-crds` | `sha256:847d26d3c088914a518e87d6045e5fe6c76b7910e284dec8f8ecebb5d6445186` |
| `ghcr.io/kagent-dev/substrate/helm/substrate` | `sha256:2098ad8f79e8d00ffe5647286745ed1bf65531ce0b930175d83c8645345ac546` |
| `ghcr.io/kagent-dev/substrate/helm/substrate-crds` | `sha256:2d1b331c4774dcb88d2d5ebcb017b294a43b4bfb5abeca719534bbc73c14c8d4` |
| `ghcr.io/kagent-dev/substrate/helm/substrate-podcert` | `sha256:b21ec973ad28c9a417ce7167269bdf403a338ce96ff72cd422b5da987f9247cd` |
| `ghcr.io/kagent-dev/substrate/helm/substrate-atelet` | `sha256:d1f92b24afe45c34b87f56446fb450f46c3e13869951df475867c7096ddf403f` |

Local patches add UI RPC allowlisting/public-MCP restrictions, optional
self-MCP registration, atelet credential-provider mounts, individual image
digests, retained verified gVisor asset URLs, Eva placement, optional atelet
priority, Substrate PostgreSQL CA mounts and optional kagent management RBAC.
CRDs are unmodified. Keep bundled broad-authority tools disabled, preserve
dependency archives/licenses and upstream version labels, and reapply/review
these patches when replacing the full chart packages. Application values and
[ai.md](ai.md) define the deployed authority boundary.

## Renovate and promotion

The repository-scoped `renovate-bot` uses the Gitea token from Vault
`kv/apps/automation/renovate:GITEA_TOKEN`; the separate upstream GitHub lookup
token is not a Gitea credential. Renovate updates are currently paused because
independent backup protection is missing. The retained configuration describes
daily discovery and promotion checks every 30 minutes; it does not establish that
updates are currently authorized. When resumed, Renovate opens reviewable updates
and does not automerge.

This is the intended update flow after independent backup protection is
established and updates are deliberately resumed:

```mermaid
flowchart TB
  discovery["Renovate dependency discovery<br/>Currently paused"] --> proposal["Reviewable update PR in Gitea"]
  proposal --> review["Operator review<br/>Tests, migrations and manual tracks"]
  proposal --> promoter["Artifact promoter<br/>Verify images, charts and transitive images"]
  promoter -.->|"Publish verified artifacts"| harbor["Harbor"]
  promoter --> check["renovate/artifacts-promoted<br/>Success on the exact PR head"]
  review --> merge["Human merge to Gitea main"]
  check --> merge
  merge --> argo["Argo CD reconciles committed configuration"]
  argo --> workloads["Cluster workloads"]
  harbor -.->|"Chart packages"| argo
  harbor -.->|"Image pulls"| workloads
```

Solid arrows show the change workflow; dotted arrows show artifact delivery.
Review and a successful check on the current PR head both feed the merge decision.

The promoter accepts only bot-owned same-repository `renovate/` branches aimed
at `main`, reads files through the forge API and never executes PR code. It
verifies images/charts and transitive images before setting
`renovate/artifacts-promoted` on the exact PR head. New commits require a new
check. Digest verification covers both amd64 and arm64 where required; existing
tags with conflicting contents must not be overwritten. Artifact availability
does not establish application compatibility, migration safety or recoverability.

Add new image/chart mappings to
[artifact-sources.json](../cluster/platform/automation/renovate/artifact-sources.json)
and the corresponding Renovate rules. Manual tracks in
[renovate-manual-tracks.yaml](../dependencies/renovate-manual-tracks.yaml) require
the documented rebuild/regeneration/ordered upgrade before changing deployment
references. Tool version updates must include their archive checksums.

Run `node scripts/check-renovate-coverage.mjs`, the promoter's two `*.test.mjs`
suites and `python3 scripts/check-repository.py` for relevant changes. Render
affected charts/Kustomize roots and inspect actual service behavior after
reconciliation. Inspect Renovate's repository result for upstream errors; a
completed Job is not proof of a complete dependency scan. The shared
`harbor-pull-creds` currently includes publication rights as well as pulls;
account for that broader authority when handling or replacing it.
