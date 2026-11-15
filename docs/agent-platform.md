# Agent platform implementation

An incomplete, owner-only preview is deployed alongside the existing AI services.
The Temporal and agent-platform Argo applications are registered in GitOps. The preview uses real pg-ai databases, the Rust API, Temporal,
worker/dispatcher, and research activity/artifact services. Its Kagent endpoint is
a synthetic fixture on the research Pod's loopback interface: it performs no real
model inference, research, or tool calls. Reports are explicitly `test_only`.

The live backend smoke test passed: both Argo applications are Healthy/Synced,
and the real API/Temporal workflow produced a labeled test report. The Open WebUI
cutover is complete with two ready replicas. A browser check verified Research
submission, live updates and a test report, memory creation/confirmation/deletion,
and the normal chat model list. The preview is not a production replacement. Existing Kagent workloads and inference routing
remain in place, and PostgreSQL backup holds remain enabled.

## Owner preview

The Open WebUI sidebar provides owner-only links to
[Research](https://chat.rcrumana.xyz/agent-platform?pane=research) and
[Assistant](https://chat.rcrumana.xyz/agent-platform?pane=assistant). Research
exercises queued admission, ordered corrections, pause/resume, cancellation and
retrieval of synthetic test reports through the real durable backend. The
Assistant pane supports memory creation, listing, confirmation and deletion;
content editing and automatic use of memories in chat remain separate work.
Schedules and the proactive inbox are unavailable. Discord and the new inference
proxy are not deployed by the preview application.

The preview manifests pin these published images:

| Component | Immutable image |
| --- | --- |
| Rust application | `harbor.rcrumana.xyz/apps-private/agent-platform@sha256:eee206a6bf889ffe170e90e482fa1a70b82ea494365558ef2c3dc4d92565c477` |
| Open WebUI overlay | `harbor.rcrumana.xyz/mirror/open-webui/agent-preview@sha256:07a1124d980e96862395ce3e1dcbe5f9705a11ea938d10fea6b7ba9478e7dd1b` |

The Rust image was built with the pinned Nix recipe and locked Cargo dependencies;
its release check phase passed 28 tests, with four external integration tests
explicitly ignored. Its source NAR hash is
`sha256-RdtveEWBIHCiNGaaA/JuptAyb+HndAOrCnoOJyKKTcQ=`. Registry manifest reads with
the existing cluster pull credential verified its published digest. Image build
checks are separate from the live API and browser checks. The frontend sends
stable request keys for memory and run mutations, and its banner explicitly
identifies the synthetic research fixture.

After the applications and migration/grants hooks are healthy, run the
[preview smoke script](../scripts/ai/agent-platform/preview-smoke.py) from the
repository root:

```sh
python3 scripts/ai/agent-platform/preview-smoke.py
```

This is a live preview test: it creates one retained test run/report, exercises
missing/wrong credentials and owner identity, checks authenticated report retrieval
and `test_only`, and creates, confirms, reads and deletes a temporary memory. It
requires Kubernetes access to read the configured bridge Secret and create a
loopback port-forward; credentials stay in process memory and are not printed.
The script checks the API's internal bridge boundary. The companion
[browser smoke script](../scripts/ai/agent-platform/ui/smoke-preview.cjs) exercises
the deployed Open WebUI bridge, research submission and SSE completion, and memory
creation/confirmation/deletion. It creates an ephemeral two-minute token for the
pinned owner in process memory, then closes its isolated browser context; this
checks the stored owner identity gate but does not test an interactive Authentik
login. It retains a labeled research run and deletes its temporary memory. Set
`PLAYWRIGHT_CORE_PATH`, `CHROMIUM_PATH`, and `EXPECTED_IMAGE` as described in the
script. Ordinary model inference, non-owner browser sessions, and a full OIDC
redirect/login cycle are separate checks.

The recorded live check used
`python3 scripts/ai/agent-platform/preview-smoke.py --timeout 180` and completed
run `9aa8a88d-5a57-4796-bd55-d6e46f17c4da` with a test-only report. API
authorization and memory creation, reading, confirmation and deletion passed.
Both preview Argo applications reported Healthy/Synced; all eight Temporal Pods,
both API replicas, and the research, worker and dispatcher replicas were Ready.
This verifies the backend preview, including its synthetic role fixture. It does
not establish real research quality, tool execution, or Open WebUI login/cutover.

Treat synthetic reports as orchestration fixtures, not answers or verified
research. The loopback fixture's sessions/tasks are held in memory; restarting it
can leave earlier preview operations uncertain, with permits retained for explicit
reconciliation. Use fresh test runs after a fixture restart. Preview records live
in pg-ai, whose archiving and backup schedules remain held. The local RGW backup
component and isolated restore examples are staged and inactive; the preview does
not establish offsite protection or tested production recovery.

## Source and contracts

The [Cargo workspace](../apps/agent-platform/Cargo.toml) contains:

- `agent-core`: deterministic run transitions, bounded profiles, append-only owner
  instructions, and draft/evidence/brief-bound review identity.
- `agent-api`: owner-authenticated runs, transactionally recorded dispatch requests,
  idempotent commands, resumable SSE event reads, and memory confirmation/deletion.
- `agent-store`: PostgreSQL-backed A2A/inference permits with generation fencing.
  Permits require reconciliation; passing their deadline does not free them.
- `agent-workflow`: pinned Temporal SDK workflow and outbox dispatcher. See
  [workflow qualification](#temporal-worker-qualification) for current execution limits.
- `agent-research`: durable A2A executor with operation identity, uncertain-send
  reconciliation, durable cancellation intent, and fenced permit release, exposed
  through an authenticated phase service with immutable PostgreSQL artifacts.
- `agent-discord`: owner/guild/channel-restricted bot with durable event/session
  records and A2A permits; deployment remains disabled pending credentials.
- `agent-model-proxy`: authenticated class selection, global inference permits,
  detached upstream draining, and conservative quarantine on ambiguous termination.
- `agent-kagent`: pinned Kagent wire adapter. Consult its source and tests for
  protocol support and ambiguous-submission handling.

`agent-api migrate` runs embedded migrations using the migration database role.
The server uses the runtime role, `DATABASE_URL`, `OWNER_SUBJECT`, and a server-only
`BRIDGE_TOKEN` of at least 32 bytes. `LISTEN_ADDRESS` defaults to loopback. Only the
verified Open WebUI bridge and owner-authorized Discord research adapter may supply
the owner header; both must present the internal adapter credential. A header alone
is never sufficient authorization. Discord first checks the configured numeric
owner, guild, and channel IDs; Open WebUI checks the stored OIDC subject. Keep the token and database credentials outside Git.

The API caps its pool at four connections per replica; two replicas reserve
eight. Temporal reserves 32 across its two database roles. The current preview
adds one dispatcher and one research service at two connections each, for 12
connections under `agent_platform_runtime`'s limit of 20. Future services must
fit both that per-role limit and the overall 60-connection envelope, including
rollouts, migrations and operational sessions.

## Infrastructure and UI

- [Temporal deployment and PKI](#temporal-infrastructure)
- [pg-ai databases, backup activation, and isolated restoration](#database-provisioning-and-local-backup)
- [Open WebUI source overlay and identity bridge](#open-webui-overlay)

The new database definitions target the existing pg-ai cluster. Local RGW backups are
for logical/operational recovery and share the storage failure domain. An offsite
backup destination is separate work. Do not remove the WAL hold until the staged
credentials and archive destination have been verified.

## Local end-to-end testing

From the repository root:

```sh
scripts/ai/agent-platform/dev/run.sh
# Keep the tested stack running for manual API exploration until Ctrl-C:
scripts/ai/agent-platform/dev/run.sh --keep
```

The runner enters a pinned Nix shell, builds the real binaries, and starts isolated
PostgreSQL and Temporal development instances plus the actual Rust API, dispatcher,
worker and research service. Only Kagent/model responses are mocked, using Kagent's
actual gRPC-Web wire protocol. It neither connects to the cluster nor calls live
inference or Discord. Ports are selected on loopback; inherited service settings
are cleared. Its state lives under `~/.cache/agent-platform/`, with its own process
cleanup and no changes to system services.

Checks include queued admission while the dispatcher is stopped, a correction
during review, worker/dispatcher restart, stale-review exclusion, authenticated
artifact retrieval, SSE reconnection, and cancellation with confirmed permit release.
`--keep` prints the API URL and the path to a mode-0600 credentials file,
never the token itself. Successful default runs remove their temporary state;
failed runs preserve local fixture logs and print their location.

All generated reports are visibly marked `test_only`. Production publication is
rejected unless the research service explicitly runs in test mode: model-produced
findings and critic approval do not establish trustworthy source evidence. This
harness qualifies orchestration and recovery, not research quality.

## Local validation

Use the pinned Nix shell; the workstation's generic rustup binaries cannot run
without NixOS dynamic-loader support:

```sh
nix-shell apps/agent-platform/shell.nix
cargo test --manifest-path apps/agent-platform/Cargo.toml --workspace
apps/agent-platform/tests/run-api-integration.sh
kubectl kustomize cluster/apps/ai/temporal >/dev/null
kubectl kustomize cluster/platform/base/data/data-definitions/postgres/pg-ai >/dev/null
python3 scripts/check-repository.py
```

The API integration script starts a disposable PostgreSQL instance on a private
Unix socket, runs the real migrations/server, and checks authorization, concurrent
idempotency, ordered corrections, cancellation, memory lifecycle, and cross-client
permit limits. It neither reads cluster credentials nor calls live inference.
The ignored admission test is run explicitly by this script. Temporal integration
tests require a separate ephemeral local server; see the workflow instructions.

[default.nix](../apps/agent-platform/default.nix) builds the application and OCI
image from the locked Cargo dependencies and pinned Nixpkgs. The published preview
digest is recorded above; future source changes require a new tested image and
its actual immutable digest before rollout.

## Remaining production gates

The preview demonstrates orchestration with synthetic outputs. Production
promotion still requires the following:

1. Qualify the real Kagent role Agents, credentials, schema contracts and long-run
   behavior against the service. Both the local runner and live preview use
   synthetic agents.
2. Add production evidence snapshots/RGW storage and semantic/citation validation
   parity with the existing research harness before enabling real publication.
   PostgreSQL draft/report receipts and exact-draft reviewer binding already work
   for local qualification; the source-evidence boundary remains deliberately shut.
3. Extend fault injection to the exact Temporal-acceptance/outbox-commit crash window,
   multi-replica races and real serving outages. Preserve the conservative uncertain
   states; do not infer remote termination from a client timeout.
4. Deploy/reroute all inference through the shared admission proxy with authenticated
   interactive/background classification, then validate chat latency under load.
5. Implement schedules, proactive inbox, memory retrieval/editing, and remaining Rust
   tool-service replacements. The UI explicitly identifies unavailable features.
6. Promote qualified immutable images and production identities/credentials, test
   backup restoration, and qualify owner/non-owner browser sessions before
   replacing synthetic roles or enabling production features. Preview Argo
   registration is already authorized. Discord remains disabled and still requires
   its bot application/token and numeric channel allowlist.
7. Retain old workflows/sessions through migration and retire experimental code only
   after recovery and behavior parity tests pass.

The preview does not enable autonomous cluster/account tool actions or proactive
delivery. GitOps reconciles its explicitly authorized workloads and credentials;
requested runs, artifacts and owner-managed memories are real database writes.

## Temporal infrastructure


The Temporal Argo application is registered for the authorized preview. It serves
the real workflow/dispatcher in the `agent-platform` namespace; only the research
role endpoint is synthetic. Registration is not evidence that dependencies or
rollout checks have passed. No Temporal UI or public ingress is enabled. The
in-cluster frontend is `temporal-frontend.temporal.svc.cluster.local:7233`.

#### Provisioning and production qualification

- Provision the `temporal` and `temporal_visibility` databases and their separate runtime and migrator roles on `pg-ai`, including the owner default privileges for runtime DML on migrator-created tables and sequences. The database provisioning and grants must complete before this application syncs. Backups and recovery for pg-ai must be operational and verified before using the service for durable production workloads.
- Populate Vault KV entries `apps/ai/temporal-postgresql-runtime`, `apps/ai/temporal-postgresql-migrator`, `apps/ai/temporal-visibility-postgresql-runtime`, and `apps/ai/temporal-visibility-postgresql-migrator`, each with a `password` property matching its database role. The existing `vault` and `ai-data-ca` ClusterSecretStores, `pg-ai-ca` CA, and Harbor pull credentials must be available in this namespace. Confirm the pg-ai server certificate includes `pg-ai-rw.databases.svc.cluster.local`.
- Verify Harbor can proxy the pinned server and admin-tools images and that cluster NetworkPolicy enforcement permits DNS and PostgreSQL access. The frontend permits clients only from `agent-platform`; update the policy if the application runs elsewhere.
- cert-manager provisions the internal CA, internode/frontend certificates, and a separate `agent-platform-temporal-client` certificate in the Temporal namespace. Frontend and internode mTLS are mandatory. Export only the client certificate/key and CA to the application namespace through a narrowly scoped Secret reader; never export the CA private key. Configure SDK client certificates and frontend DNS verification. Qualify leaf rotation before activation; plan an overlapping trust-bundle rollout for CA rotation. Certificate existence does not itself authorize individual Temporal API actions.
- Verify cluster capacity and three available storage nodes for eight Temporal pods. The deployments target storage nodes and require replicas of each service to run on separate hosts. Validate schema setup, application integration, failover, monitoring, and restore before production traffic. The namespace setup job creates the `agent-platform` Temporal namespace with 30 days of retention; if it already exists, the chart leaves its current retention unchanged, so verify and update it explicitly if needed.

#### Operations

The four services have two replicas each and both SQL stores have a per-process maximum of two connections. At eight pods this is at most 32 connections; rolling updates have zero surge. The serial schema job adds at most one at a time, leaving 27 connections of the 60-connection total for the application and any operational sessions. With two API replicas capped at four each, 19 remain for workers and operational sessions. Scale, rollout strategy, migrations, administrative sessions, and application pools must remain within that overall budget. Changing the 128 history shards after initial schema setup is unsupported.

Schema setup is a Sync hook after ExternalSecrets and before server resources. It uses migrator credentials; servers use runtime credentials. On every sync Argo replaces the previous hook Job. A failed migration blocks the sync; diagnose it rather than bypassing it. Existing servers may continue running during an upgrade, so check Temporal's supported upgrade and schema compatibility procedures before changing versions. Database grants must include future objects created by each migrator.

Chart source is the official Temporal Helm chart 1.8.0 (archive SHA256 `e65b454d620129f3d7da2c16611a7f754e2d89b20b7a135dc5f0916a062f3a9e`), with Temporal server/admin tools 1.32.2. The checked-in render avoids requiring Argo CD's Kustomize Helm integration. After changing the chart or values, regenerate `rendered.yaml` with `helm template temporal chart -n temporal -f values.yaml` from `cluster/apps/ai/temporal`, review the diff, and run `kubectl kustomize .` from that directory. Update the schema Job patch target if the chart changes its generated job name; verify the rendered Job uses migrator credentials and does not create databases. Image digests are Docker Hub manifest-list digests resolved for the exact pinned tags.

## Database provisioning and local backup


The manifests in `cluster/platform/base/data/data-definitions/postgres/pg-ai`
reuse the existing three-instance `pg-ai` cluster, which hosts Open WebUI plus the three
agent-platform databases below. No additional PostgreSQL cluster is needed for
normal operation. Use `pg-ai-rw.databases.svc.cluster.local:5432` with
`sslmode=verify-full` and the `pg-ai-ca` public CA. Runtime connection limits
are 20 per role; each migration role is limited to three connections. Together
with Open WebUI's 80, these fit below PostgreSQL's 200-connection setting;
application pool limits must fit those role limits across all replicas.

| Database | Runtime login | Owner/migration login | Vault key suffix under `kv/apps/ai/` |
| --- | --- | --- | --- |
| `temporal` | `temporal_runtime` | `temporal_migrator` | `temporal-postgresql-{runtime,migrator}` |
| `temporal_visibility` | `temporal_visibility_runtime` | `temporal_visibility_migrator` | `temporal-visibility-postgresql-{runtime,migrator}` |
| `agent_platform` | `agent_platform_runtime` | `agent_platform_migrator` | `agent-platform-postgresql-{runtime,migrator}` |

Each Vault entry has a `password` property. External Secrets creates the
corresponding basic-auth Secrets named `{temporal,temporal-visibility,agent-platform}-postgres-{runtime,migrator}`
in `databases`, with fixed `username` and Vault-backed `password`. The same
Vault keys may be projected into the application's namespace; never grant
application ServiceAccounts permission to read the database namespace's Secrets.

`agent-role-bootstrap.yaml` follows the existing Password/PushSecret Vault
pattern: generators seed missing passwords with `IfNotExists`, preserve existing
Vault values, and do not delete them when Kubernetes resources disappear.
The `vault` ClusterSecretStore and its existing ESO authentication must be ready
and authorized for these paths. This is initial seeding, not password rotation.
Retain recoverable Vault credentials outside the cluster before relying on them.
No passwords or RGW access keys are stored in Git.

CNPG manages the roles and retained `Database` resources. Only the migrator owns
its database and `public` schema; no new role has superuser, role-creation,
database-creation, replication, or bypass-RLS privileges. The Sync hook grants
Jobs authenticate as the corresponding owner, revoke PUBLIC database access and
schema creation, and grant the runtime role CONNECT, schema USAGE, table CRUD,
and sequence USAGE/SELECT. Default privileges cover future objects created by
that migrator. Runtime roles have no membership in the owner roles. Migrations
must use the migration credential and create objects as that login, or their
default grants will not apply. New schemas require their own explicit grants.

Sync order is password seed, role Secrets, Cluster roles, databases, SQL
ConfigMap, then grants Jobs. Wait for the three Database resources to report
successful reconciliation and all three grants hooks to finish before running
Temporal schema initialization or agent-platform migrations. The Temporal
application owns its versioned schema Jobs; this directory does not create
Temporal tables. Run initialization/update against both Temporal databases with
the matching migration credentials; keep migration credentials out of running
server Pods. Re-running the grants hooks after migrations also covers existing
objects. Failed hooks must block application rollout until reconciled.

Validate ownership and privileges using the intended runtime and migrator
credentials without printing them. Runtime should read/write migrated tables,
fail `CREATE TABLE`, fail owner impersonation, and fail connection to the other
two agent databases. A separate migration login should successfully apply the
pinned schema update. Confirm all role Secret ExternalSecrets are Ready; a
Kustomize render alone cannot establish any of these runtime properties.

#### Local backup staging

The default kustomization preserves both safety holds: WAL archiving is skipped
and the daily backup schedule is suspended. The `local-backup` **component is
excluded**. Nothing in this change starts backup traffic. The separate
`restore` kustomization is also excluded and must never become part of the
production Argo application.

Before activating local backups, provision a `backup-pg-ai` identity against the
existing retained `rook-ceph/backups` OBC. Its bucket policy must permit only
`backups/cnpg/pg-ai/*` and prefix-scoped listing; device Restic repositories must
remain outside this identity's permissions. This RGW preparation is not activated
by the owner preview. The expected generated Secret is
`rook-ceph/rook-ceph-object-user-backups-backup-pg-ai`, with `AccessKey` and
`SecretKey`. Do not use the OBC's bucket-owner credentials, recreate the OBC, or
apply a bucket-wide expiration rule.

The local component uses `https://s3.rcrumana.xyz`, region `us-east-1`,
`s3://backups/cnpg` and Barman `serverName: pg-ai`. It retains 14 days of recovery
history, compresses base backups and WAL, and prefers a standby for base backups.
This is a physical backup of **all** pg-ai databases, including Open WebUI.
Individual logical recovery requires an isolated physical restore followed by
`pg_dump`, described below. RGW and PostgreSQL reside on the same Ceph cluster;
this provides operational/PITR and logical recovery only. It is not offsite or
independent disaster recovery and does not remove other cluster backup holds.

The pinned CNPG 1.30.1 CRD supports native `barmanObjectStore`; its PostgreSQL
image must include compatible Barman Cloud tools. Native integration is
deprecated, and must be migrated to the Barman Cloud plugin before a CNPG
version that removes it. Do not install unpinned plugin resources merely to
activate these manifests. References:
[CNPG native object backup](https://cloudnative-pg.io/documentation/current/appendixes/backup_barmanobjectstore/),
[Barman plugin migration](https://cloudnative-pg.io/plugin-barman-cloud/docs/migration/).

#### Bootstrap and activate local backups

1. Reconcile the Rook identity and prefix policy. Through an authorized secure
   process, copy its generated access key and secret into Vault KV v2 at
   `kv/backups/postgres/pg-ai/s3`, properties `access_key_id` and
   `secret_access_key`. Use a pipe or protected temporary input, never terminal
   output, shell arguments containing values, shell tracing, or Git. Preserve
   the credentials in the recovery record outside Ceph as well.
2. Reconcile only `local-backup/s3-credentials.yaml` in `databases` first. Wait
   for `ExternalSecret/pg-ai-backup-s3` Ready and the target Secret to exist with
   all three expected keys. Validate this identity can put/get/list/delete a
   disposable object under `cnpg/pg-ai/`, and is denied root listing and access
   to both Restic prefixes. Verify endpoint TLS from the cluster. Do not print
   Secret data during these checks. A Ready Secret alone does not prove S3
   access or verify the image's Barman tools.
3. After those checks, add the following to the `pg-ai` root
   `kustomization.yaml` in a reviewed activation change, render it, and reconcile
   the pg-ai Argo application:

   ```yaml
   components:
     - local-backup
   ```

   This removes the WAL hold and adds the real object-store configuration; the
   daily schedule remains suspended. Observe successful continuous archiving
   and `Cluster/pg-ai` conditions, and inspect archiver failures/WAL capacity.
   Failed archiving can fill the 30 GiB WAL volume; resolve failures promptly.
4. Apply `local-backup/initial-backup.yaml` explicitly. Wait for
   `Backup/pg-ai-local-initial` to reach `completed`, record the backup ID/time,
   and verify the catalog and WAL objects exist under the expected prefix.
   A created Backup resource is not evidence of success.
5. Complete the isolated restore drill below. Only after it passes, set
   `local-backup/schedule.yaml` `suspend: false` in Git and reconcile. The
   existing six-field schedule is daily at 03:30 UTC. Track completed backups,
   continuous archiving, retention, and restore-test age. Rotation requires a
   coordinated RGW/Vault/ESO/CNPG change and another backup validation.

To validate the staged component before activation without editing the working
base, copy the `pg-ai` manifest directory to a temporary location, append the component stanza
to the copied root kustomization, and run `kubectl kustomize` on that copy.
`kubectl kustomize` directly against a Component is not a standalone build.

#### Isolated restore and logical recovery drill

Keep applications pointed at `pg-ai-rw`. Inspect the completed backup catalog
and select the recovery point before starting. The checked-in restore requests
the latest recoverable point; to exercise PITR, set an explicit UTC
`spec.bootstrap.recovery.recoveryTarget.targetTime` in a scratch copy and retain
the chosen value in the drill record. Do not change the production cluster's
bootstrap settings or restore data over its PVCs.

1. Ensure enough scratch capacity for a single instance (50 GiB data plus
   30 GiB WAL). Render `kubectl kustomize .../pg-ai/restore`. Apply its
   NetworkPolicy **before** its Cluster, so a restored database is never exposed
   before isolation exists. The policy permits operator control access on
   port 8000 from `cnpg-system`, and excludes application client traffic. Do not
   expose a public service or change production DNS. The example uses the
   existing `databases/pg-ai-backup-s3` credential, so it requires the credential
   staging step above. Prefer a separately provisioned read-only recovery
   identity when operationally available.
2. Apply `restore/cluster.yaml`. The temporary cluster has distinct
   `pg-ai-restore-*` services/PVCs, restores the source server `pg-ai`, and has no
   backup configuration, so it cannot archive into the source prefix. Wait for
   recovery completion and Ready; inspect recovery logs without exposing
   credentials. The one-instance scratch cluster is deliberately outside the
   normal three-instance service contract.
3. Use `kubectl exec`/local PostgreSQL socket access in the restore Pod for
   inspection. Inventory all four application databases, inspect Temporal's
   two schema versions and row counts, agent-platform migration version and
   representative records, plus Open WebUI content. Verify records around the
   chosen recovery time. For stronger acceptance, run a scratch Temporal
   service/application validation with separate client configuration and no
   production workers or external side effects. Do not redirect existing
   services to the restore cluster.
4. For a selected database's logical recovery, run `pg_dump --format=custom`
   against the recovered instance and stream to a protected file outside its
   Pod. Record the source backup, target time, database, schema version and
   checksum. Inspect with `pg_restore --list`; restore into another empty
   scratch database with the intended owner and validate contents. Selective
   reimport to production is a separate reviewed recovery operation. Preserve
   related Temporal default/visibility and agent-platform application recovery
   boundaries; restoring only one database can leave cross-service state
   inconsistent.
5. Record the measured recovery time, missing data window, validation results,
   and artifact location. Remove the scratch cluster/NetworkPolicy and its
   identified scratch PVCs after retaining the drill evidence. Never remove
   source pg-ai PVCs or source RGW objects as drill cleanup.

Offline checks: render the held base, a temporary component-enabled copy, the
isolated restore, and the Rook cluster kustomization. Validate CNPG resources
against the pinned 1.30.1 CRD schema. These checks establish manifest structure;
actual S3 permissions, backup success and isolated recovery remain activation
requirements and have not been executed by this change.

## Open WebUI overlay


The v0.13.0 source overlay is selected for the authorized owner preview. It adds
owner-only Research and Assistant links, run controls, test-report display and
memory management. Ordinary chat retains its existing model-serving paths.
Scheduling and the agent inbox are explicitly unavailable. The backend runs real
Temporal workflows against synthetic preview role responses; the UI marks their
reports as test-only. Image selection alone does not establish a healthy rollout
or successful owner login.

Prepare a fresh build context with `scripts/ai/agent-platform/ui/prepare.sh /tmp/openwebui-agent-build`. The script verifies the official v0.13.0 source archive SHA256, fails if expected integration anchors change, and injects only the bridge, navigation, and page. Build locally with `docker build -t openwebui-agent:local /tmp/openwebui-agent-build` (or a compatible builder). The Dockerfile rebuilds the frontend using the upstream lockfile and uses the repository's pinned v0.13.0 image for the backend. It overwrites the image's `main.py` with the exact source version plus the router registration: audit any other local Open WebUI patches before combining images. The preview image pin is recorded above. Qualify a new build and the owner browser
flow before promoting later changes.

Configure the Open WebUI server with `AGENT_PLATFORM_OIDC_PROVIDER=oidc` (the actual configured Open WebUI OAuth provider key, not the display name), `AGENT_PLATFORM_OWNER_SUBJECT` equal to the exact Authentik OIDC `sub` stored in that user's Open WebUI OAuth mapping, `AGENT_PLATFORM_BRIDGE_TOKEN` matching the Rust API's `BRIDGE_TOKEN`, and `AGENT_PLATFORM_API_URL` pointing to its internal origin, for example `http://agent-platform-api.agent-platform.svc.cluster.local:8080`. Supply the token as a server-only secret of at least 32 bytes; never send it to the browser. The Rust API's `OWNER_SUBJECT` must match the same exact subject. Verify the stored OAuth mapping and provider key before activation; never use email or a client-supplied identity header. A bearer-authenticated Open WebUI session is required, and the verified user's stored provider/subject pair is checked on every bridge request. Ensure Open WebUI account linking and OAuth provider configuration cannot let another user acquire this mapping. Protect Open WebUI-to-API traffic and restrict API access to the bridge; the bridge token authenticates this internal hop. The bridge forwards only allowlisted routes, content type, idempotency key and SSE cursor, with no redirects.

Before promotion, test owner and non-owner sessions, direct guessed bridge paths and spoofed headers, API failure, reconnect and cancellation behavior, and the normal chat flow. Verify backend route registration, OAuth linkage, server secret injection, network policy, and TLS on the deployed internal hop. SSE reconnects with the last event ID and stops after five consecutive failures; select the run to retry after that. Pending run and command submissions reuse a session-scoped idempotency key for identical requests after an ambiguous failure; successful or definitively rejected submissions clear it.

## Temporal worker qualification


The worker uses pinned Temporal Rust SDK 1.2.0. `dispatcher` consumes the API outbox
and projects confirmed workflow outcomes into owner-visible state and events.
Publication is committed by the research service under the same run-row lock used
by API commands: a newer instruction, pause/cancel, or pending command fences it.
Immutable phase receipts allow an ambiguous publication response to replay without
creating another report. Missing/closed workflow commands are blocked explicitly;
they are not silently acknowledged and do not starve unrelated runs.

The dispatcher uses `DATABASE_URL` with two connections per replica. Worker and
service share `RESEARCH_ACTIVITY_TOKEN` (at least 32 bytes). The worker requires
`RESEARCH_ACTIVITY_URL`; `TEMPORAL_TASK_QUEUE` defaults to `agent-research`.
Temporal connection and TLS configuration use the SDK's environment configuration.

The shared Rust protocol is in `agent-core::protocol`. Activities carry the stable
application run UUID, full ordered brief and revision, cycle, task, findings,
separate critic feedback, and immutable draft ID. Phases are `plan`, `research`,
`draft`, `review`, `publish`, and `cancel`. The worker validates exact matching
review/publication digests. Stable Temporal execution/activity identifiers form the
idempotency key; retries retrieve durable receipts or reconcile the existing A2A
operation rather than blindly resending.

Corrections interrupt stale phase waits and replan from the new instruction history.
The service's background reconciler observes/cancels abandoned persisted operations
without dispatching new work. Cancellation creates a run-level tombstone, so no
late request can create work after the terminal scan. Permits are released only on
confirmed remote termination. Pause/resume operate on an active workflow. Budget
exhaustion cleans up remote work and projects an explicit failure; it does not
present a closed workflow as resumable. Start a new run to extend a closed run's
budget. Failed cleanup remains unresolved rather than claiming cancellation.

The activity service requires `DATABASE_URL`, `KAGENT_URL`, `KAGENT_TOKEN_PATH`,
optional `KAGENT_CA_PATH`, `KAGENT_AGENT_NAMESPACE`, and four distinct configured
Agent names: `KAGENT_PLAN_AGENT`, `KAGENT_RESEARCH_AGENT`, `KAGENT_DRAFT_AGENT`,
`KAGENT_REVIEW_AGENT`. Its database pool is limited to two connections; the planned
budget reserves room for later executor capacity. The preview configures four
synthetic role names and `TEST_MODE=true` against the loopback fixture. `LISTEN_ADDRESS` defaults to
loopback port 8082. `TEST_MODE=true` permits only marked qualification artifacts;
false/default denies report publication. No real fleet defaults are silently assumed.

For isolated SDK tests (from the workspace), use the pinned dev shell and set
`TEMPORAL_CLI` to its `temporal` executable, then run
`cargo test -p agent-workflow --test temporal -- --ignored`. The full local runner
above additionally exercises PostgreSQL dispatch and the real activity service.

## Inference proxy and Discord configuration

The model proxy requires `INTERACTIVE_KEY`, `BACKGROUND_KEY`, `UPSTREAM_CHAT_URL`,
`UPSTREAM_API_KEY`, and `DATABASE_URL`. Keys must differ; caller-controlled priority
is rejected. It uses two database connections per replica. Its default local bind
is `127.0.0.1:8081`; upstream execution timeout is at most 3600 seconds. A clean
stream with `[DONE]` is required before releasing a streaming permit; ambiguous
transport failures retain it. Slow consumers may lose their response while the
proxy continues draining upstream. No expiry sweeper is implemented.

The current single LiteLLM gateway credential does not distinguish agent traffic
from chat. Before enabling the model proxy beyond the preview's disabled state, introduce a
separately credentialed internal background gateway route while preserving the public chat model name. Discord
interactive model calls also need the interactive route; A2A admission class alone
does not classify the downstream inference call.

Discord's non-secret [configuration example](../apps/agent-platform/crates/discord/config.env.example)
contains owner ID `391415540628848661` and guild ID `1571247565851336704` (Ryan's
Homelab). The bot application/token and numeric allowed channel IDs are still
required. Configure the privileged Message Content intent for gateway message
handling. Keep the token in Vault, never in this file or chat. The adapter has no
automatic uncertain-task reconciler: retained permits must be reconciled before
retry/release, and their timestamps alone do not establish Kagent termination.
Discord message ledgers contain private text and need conversation retention and
access controls before deployment.

The earlier full-service capacity proposal totals 60: Temporal 32, API 8,
dispatcher 4, model proxy 4, Discord 2, research execution 8 and operational
sessions 2. Its 28 application connections exceed `agent_platform_runtime`'s
current limit of 20, so that allocation is not qualified for activation. Reduce
pool/replica allocations or review the database role and cluster connection
budgets before enabling those additional services. The current preview's API,
dispatcher and research pools total 12 application connections; the model proxy
and Discord remain disabled. Preserve both role and cluster limits through
rolling updates and schema jobs.
