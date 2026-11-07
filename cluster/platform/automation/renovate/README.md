# Dependency updates and Harbor promotion

Gitea `rcrumana/k8s-cluster` is the authoritative deployment repository. Both
Renovate and its artifact promoter target this repository through Gitea's API.
The old GitHub copy is not an input to Argo CD; opening updates against it does
not update the running cluster.

The restricted, passwordless `renovate-bot` service account has repository write
access to this repository, without Gitea administrator privileges. Its PAT has
`read:user`, `read:organization`, `write:repository` and `write:issue` scopes.
Vault `kv/apps/automation/renovate:GITEA_TOKEN` supplies it through ESO. The
existing `RENOVATE_TOKEN` property remains the GitHub upstream lookup token,
exposed as `GITHUB_COM_TOKEN` to Renovate. Credentials never belong in this
ConfigMap, repository, job arguments or logs.

The promoter accepts only bot-owned `renovate/` branches from this same
repository targeting `main`. It retrieves files through the configured API,
never an arbitrary raw URL. It verifies image architectures/digests and chart
artifacts before posting `renovate/artifacts-promoted` to the exact PR head.
A new head requires another promotion check. Recently merged PR recovery is
bounded by `MERGED_PR_RECOVERY_HOURS`; it does not treat unmerged closed PRs as
approved work.

Gitea and GitHub API support share the artifact verification logic. Gitea file
responses are decoded from base64, commit statuses use its `status` property,
and list requests paginate with both API limit parameters. Tests cover these
contracts, credential routing, pagination and untrusted PR rejection:

```sh
node cluster/platform/automation/renovate/promoter.test.mjs
node cluster/platform/automation/renovate/promoter-forge.test.mjs
node scripts/check-renovate-coverage.mjs
```

Renovate still opens reviewable changes; existing major/platform approval gates
and `automerge: false` are retained. A successful artifact check confirms
availability and identity, not application compatibility, schema migration
safety, backup recoverability or post-deployment service health. Manual tracks
identify custom builds, vendored charts and ordered upgrades that require a
separate procedure.

Renovate keeps only its dependency cache on the 5 GiB `renovate-cache` claim;
repository working directories remain ephemeral. The cache reduces repeated
registry lookups between scheduled runs. It does not bypass upstream anonymous
pull quotas, and a completed Kubernetes Job alone is not evidence of a complete
dependency scan: inspect Renovate's repository result for external-host errors.
Jobs have a 30-minute deadline and no Kubernetes API token. Discovery runs daily
at 09:15 America/Los_Angeles; the promoter checks reviewable changes every
30 minutes. Neither schedule merges dependency updates automatically.

Inspect `automation/renovate` and `automation/renovate-promoter` jobs after a
credential or platform change. Validate a Gitea dry run before the first live
run, then verify a real PR and its status refer to the current Gitea tree.

## Artifact verification and safety

It reads changed files through the configured forge API and never checks out or executes pull
request code. Images are copied by digest and verified after upload. Existing tags
with different content are never overwritten. A legacy single-platform Harbor image
is accepted as equivalent to an upstream multi-platform tag only when its immutable
image config digest matches every platform listed in `requiredPlatforms`; this
mixed-architecture cluster requires `linux/amd64` and `linux/arm64`. Mirrored Helm charts are pulled from their
cataloged upstream, rendered with the pull request's value files, and have all mapped
transitive images promoted before the chart is pushed. Cataloged chart version
policies are enforced again by the promoter as a merge-safety backstop.

The promoter publishes the commit status `renovate/artifacts-promoted`. Configure
that status as a required check before merging Renovate pull requests.


The shared `harbor-pull-creds` Docker configuration currently supplies Harbor
publication access to `mirror` and `thirdparty-charts`, plus reads from
`apps-private`. Despite its name, this is broader than a pull-only credential.
Split publication and workload pull identities during credential maintenance.
Promoter pods have no Kubernetes service-account token or RBAC.

Crane and Helm updates must change their release archive checksums with the
versions. `CRANE_SHA256` and `HELM_SHA256` are verified before executing either
downloaded tool. The current promoter uses Helm 4, matching Argo CD's renderer.
Manual tracks
report drift without claiming that a rebuilt private image or regenerated
manifest is ready. Never merge a manual-track-only version bump as a completed
upgrade.

## Adding dependencies

1. Add the exact Harbor-to-upstream prefix to `artifact-sources.json` when it is a
   new image namespace, and add the matching lookup rule to the root `renovate.json`.
2. Add every new mirrored chart to the catalog with its Argo application path and
   true upstream repository.
3. Add a `# renovate: datasource=... depName=...` annotation for version values in
   scripts, bootstrap files, Dockerfiles, or manual compatibility tracks that normal
   Renovate managers cannot safely update.
4. Run:

   ```bash
   node scripts/check-renovate-coverage.mjs
   node cluster/platform/automation/renovate/promoter.test.mjs
   docker run --rm -v "$PWD:/repo" -w /repo \
     ghcr.io/renovatebot/renovate:44.221.6 \
     renovate-config-validator renovate.json
   docker run --rm -v "$PWD:/repo" -w /repo \
     --entrypoint /bin/bash ghcr.io/renovatebot/renovate:44.221.6 \
     -ec 'install-tool helm 4.3.1 >/dev/null; node scripts/check-chart-artifact-coverage.mjs'
   kubectl kustomize cluster/platform/automation/renovate >/dev/null
   ```

Gitea's chart appends `-rootless` to its ordinary image tag. Its explicit
`image.fullOverride` keeps that suffix and digest together for registry lookups;
a dedicated regex manager updates both the version label and complete image
reference. The generic Helm values manager is disabled only for that file to
avoid selecting the rootful image's digest. qBittorrent uses Docker Hub tag
discovery because its lscr.io tag listing fails; promotion still verifies the
actual lscr.io artifact. Shorthand nonrelease tags are excluded for Gitea,
runner and Lidarr, and descheduler remains aligned with Kubernetes 1.36.
