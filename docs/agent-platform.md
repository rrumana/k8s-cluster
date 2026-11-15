# Agent platform implementation

An incomplete agent platform is being extended alongside the existing AI services.
Research and Assistant remain owner-only; Discord is a separate community guide
restricted to approved guilds/channels. It uses pg-ai, the Rust API, Temporal worker/dispatcher, durable
research execution and immutable report receipts. The current implementation and
rollout configuration add real public-search role Agents, recurring schedules,
an internal inbox and the Discord adapter. Research is labeled **model-generated
and unverified**; exact-draft review and source-reference checks do not establish
factual accuracy.

The v7 UI (image digest prefix `cc2b`) is live with two ready replicas and
Healthy/Synced Argo status. All four theme/viewport checks passed for the native
Research Globe icon and single-column Assistant layout. A real, unverified
research report completed on backend image prefix `10810`; API authorization and
memory CRUD checks passed. An actual Temporal Schedule triggered a Tick workflow,
completed real research and delivered its report to the inbox; read/dismiss and
schedule cleanup passed. Discord REST authentication, guild membership, channel visibility and
Gateway READY passed; the owner also confirmed receiving a reply on the preceding
adapter. The community backend is deployed and its fresh gateway is READY;
community Discord message delivery remains a separate qualification. Earlier
synthetic checks remain historical baseline evidence. PostgreSQL backup holds
remain enabled, and the local RGW backup component remains staged and inactive.

## Owner interface and capabilities

The Open WebUI sidebar links to
[Research](https://chat.rcrumana.xyz/agent-platform?pane=research) and
[Assistant](https://chat.rcrumana.xyz/agent-platform?pane=assistant). The responsive
Research layout keeps the brief, selected run, ordered instructions and report
in the main column, with run history alongside; narrower screens stack these
sections. The v7 Assistant update stacks Inbox, Memories and Schedules in a single
column and gives Research the native Globe navigation icon. It is live with the
layout checks described above; earlier layouts placed memory controls beside
schedules and inbox.
This is a bounded owner workflow, not a complete personal assistant.

Research supports submission, SSE updates, corrections, pause/resume,
cancellation and report retrieval. Reports display `Test only` for fixtures or
`Unverified` for model output. Memory controls create, list, confirm and delete
records; unconfirmed memories expire after 30 days. Content editing and implicit
memory retrieval into chat/research remain separate work.

The owner-authenticated `/api/agent-platform/v1/capabilities` endpoint controls
availability. `RESEARCH_MODE=synthetic` identifies fixture responses with no model
or tools; `unverified` identifies model-generated output. Missing/invalid mode
returns `unknown`, and the UI disables new research and schedule runs. Scheduling
requires an explicit operator qualification flag. `discord_enabled` reflects only
`DISCORD_ENABLED=true` on the API, defaulting to false; it is configured
availability, not evidence that the Discord gateway is connected.

Current immutable image selections are recorded in the
[Rust application kustomization](../cluster/apps/ai/agent-platform/kustomization.yaml)
and [Open WebUI deployment](../cluster/apps/ai/openwebui/deployment.yaml). Build
with the pinned Nix recipe and locked Cargo dependencies, and publish a new actual
digest after source changes. Image publication, configuration flags and Argo
registration are separate from live behavior qualification.

## Schedules and internal inbox

Owner schedules contain a name, explicitly public brief, recurring interval and
bounded profile. Intervals range from 15 minutes to 31 days; at most 20 schedules
are retained as active/paused per owner. Profiles allow fanout 1–4, budget 60–1800
seconds and 1–2 review cycles, defaulting to 2/600/2. Creation requires
`public_brief: true`; the UI explains that only the supplied public brief is sent,
with no implicit private memories, chats or cluster context. Agents must have
public read tools and no external-write tools. This is a capability/data-flow
qualification, not an automatic sensitive-text classifier.

The `agent-proactive` process uses the pinned official Temporal Schedule API on
`PROACTIVE_TASK_QUEUE` (default `agent-proactive`). Each durable tick admits a
normal research run and the existing transactional outbox. A PostgreSQL row lock,
occurrence identity and one-active-run fence suppress duplicate retries and
catchup bursts. Pause/delete fence new admissions immediately, even while a
Temporal RPC is unresolved. They stop future work and do not cancel an existing
run; use its run controls for that. Run now starts one explicit occurrence, and
replaying its request key retrieves the same run.

Completed reports and terminal failures/cancellations are projected into the
owner's internal inbox. Completed items must reference the exact run report and
approved digest. The UI opens the run, marks items read and dismisses them.
Projection is idempotent across replicas. No scheduled email, Discord notification
or autonomous cluster/account mutation is enabled by this delivery path.

New work fails closed unless the API and proactive process have
`PROACTIVE_TEST_MODE=true` for fixtures or
`PROACTIVE_READ_ONLY_QUALIFIED=true` after the public-role/data-flow audit.
Pause/delete remain available when admission is disabled. The current rollout
configuration selects real public roles with the qualification flag. One live
Schedule-to-Tick-to-research/inbox smoke passed as recorded below; prolonged
recurrence, outages and arbitrary brief quality remain separate qualifications.

## Verification paths

Backend image prefix `10810`, deployed at commit `2453b03`, reached seven
available Deployments with nine replicas and Healthy/Synced Argo status. The new
Discord Pod reported Gateway READY. UI v7 (digest prefix `cc2b`) reached 2/2 ready
replicas and passed all four live theme/viewport checks, including its native
Globe icon, single column and one visible Assistant section.

Direct real-research run `b9967d92-2a3b-46e8-b35b-56d96d4cc84f` completed all four
role Agents and published report `53f7356f-0b9f-57b2-aef1-27f9c527d067` in about
100 seconds. The report has `test_only=false`, and its digest equals the run's
approved digest. API authorization and memory create/read/confirm/delete passed.
This establishes execution and exact-artifact publication, not independently
validated research quality. The reviewer approved the report, but its service
qualification footer brought the total to about 230 words against a 200-word
brief; strict overall word-limit compliance is not established. The preceding
run `43ccf715-05bc-4b04-b711-ac68d19843ca` had two real review cycles and was
rejected for word count and duplicate references before the follow-up fixes.

A community-Agent A2A probe used the Discord ServiceAccount's audience-bound token
through the invocation gateway after role commit `7f59a45`. Session
`01a1de33-10a0-7244-9bdb-719c8ea49879`, task
`01a1de33-11f2-782f-aa09-77eaa7bf7183`, used Harness
`platform-discord-community` and called `list_workloads`. Its Jellyfin 1/1-ready
answer was corroborated against Kubernetes and included the exact service URL,
Quick Connect guidance and the caveat that ingress/login/playback were not tested.
This probe establishes the role/tool route, not Discord HTTP delivery or shared
channel-context behavior. The owner-confirmed reply predates the expanded
community adapter; member/role-mention delivery remains to be tested.

The earlier synthetic baseline completed run
`9aa8a88d-5a57-4796-bd55-d6e46f17c4da`, exercised API authorization and memory
create/read/confirm/delete, and checked the original owner UI and normal chat model
list. It did not establish real research quality or this iteration's behavior.

The [preview smoke](../scripts/ai/agent-platform/preview-smoke.py) reads the
capability mode and checks the corresponding report marker: `test_only` for
synthetic fixtures, or model-generated/unverified for real research. It also
checks API authorization and memory controls; passing it is not independent
verification of research quality. The
[browser smoke](../scripts/ai/agent-platform/ui/smoke-preview.cjs) checks owner
bridge/navigation behavior using an ephemeral owner token; it does not qualify a
full interactive Authentik login or non-owner session. The layout scripts under
`scripts/ai/agent-platform/ui/` exercise the responsive page independently of
research quality.

After direct real-research qualification, run the
[proactive smoke](../scripts/ai/agent-platform/proactive-smoke.py):

```sh
nix-shell scripts/ai/agent-platform/dev/shell.nix --run \
  'python3 scripts/ai/agent-platform/proactive-smoke.py --timeout 600'
```

It uses the existing protected bridge-Secret read and loopback port-forward,
creates one explicitly public Temporal-documentation schedule and verifies
pause/resume synchronization. The pinned official Temporal CLI uses temporary
mode-0600 client certificates and hostname-verified mTLS to trigger that exact
Schedule once; an ambiguous trigger is never repeated. The script checks the
Schedule action, Tick workflow input and completed result against the admitted
research run, then pauses future occurrences. It awaits the report/inbox, reads
and dismisses the inbox item, and deletes the schedule in `finally`, confirming
both API deletion and exact Temporal Schedule absence. Runs/reports remain as
evidence; credentials are never printed and temporary files are removed. Unknown
cleanup is reported explicitly rather than claiming that no schedule remains. The script accepts `synthetic` or `unverified` capability modes
and makes no independent-quality claim.

The live smoke passed on image prefix `10810`: Schedule
`101f9fdf-a06d-43e5-bcb5-0803b6ba6248` triggered exactly once, and completed Tick
`proactive-tick-101f9fdf-a06d-43e5-bcb5-0803b6ba6248-2026-11-15T08:04:34Z`
returned research run `da914609-b920-5934-8561-0e44c24d059a`. That run completed
report `8b86c16c-af25-5a8d-8ae2-89394e1f6193` in about 86 seconds. The report has
`test_only=false`, its digest matches the run's approved digest, and inbox read
and dismissal timestamps persisted. Future occurrences were paused while research
ran. Final cleanup confirmed the database tombstone synchronized at version 5 and
the exact Temporal Schedule was absent. Neither smoke schedule remains active.

The first helper attempt created Schedule
`86ab9d8a-a1fe-4a70-88e1-2916950b5f7b` but hit a CLI 1.9.1 option-parsing issue
before any trigger or run admission. Using `--tls=true` fixed the helper. Its
database deletion and exact Temporal absence were confirmed before the fresh
successful attempt. This helper failure was not a research or scheduler backend
failure.

Preview records are real pg-ai database writes. WAL archiving and backup schedules
remain held; staged local RGW backups do not provide offsite protection or tested
production recovery. Keep important inputs/results independently recoverable.

## Source and contracts

The [Cargo workspace](../apps/agent-platform/Cargo.toml) contains:

- `agent-core`: deterministic run transitions, bounded profiles, append-only owner
  instructions, and draft/evidence/brief-bound review identity.
- `agent-api`: owner-authenticated runs, transactionally recorded dispatch requests,
  idempotent commands, resumable SSE events, memory controls, owner schedules,
  inbox controls and configuration-derived capabilities.
- `agent-store`: PostgreSQL-backed A2A/inference permits with generation fencing.
  Permits require reconciliation; passing their deadline does not free them.
- `agent-workflow`: pinned Temporal SDK workflow and outbox dispatcher. See
  [workflow qualification](#temporal-worker-qualification) for current execution limits.
- `agent-research`: durable A2A executor with operation identity, uncertain-send
  reconciliation, durable cancellation intent, and fenced permit release, exposed
  through an authenticated phase service with immutable PostgreSQL artifacts.
- `agent-discord`: owner/guild/channel-restricted bot with durable event/session
  records, per-channel reconciliation, fenced A2A permits and conservative
  reply-delivery receipts; live Gateway READY and an owner-confirmed reply are
  established, while the expanded community behavior awaits qualification.
- `agent-model-proxy`: authenticated class selection, global inference permits,
  detached upstream draining, and conservative quarantine on ambiguous termination.
- `agent-proactive`: persisted public-brief schedules, official Temporal scheduling,
  duplicate/overlap fences and internal inbox projection.
- `agent-invocation`: TLS workload gateway with Kubernetes TokenReview, exact
  service-account/Agent allowlists and restricted gRPC-Web methods.
- `agent-kagent`: pinned Kagent wire adapter. Consult its source and tests for
  protocol support and ambiguous-submission handling.

`agent-api migrate` runs embedded migrations using the migration database role.
The server uses the runtime role, `DATABASE_URL`, `OWNER_SUBJECT`, and a server-only
`BRIDGE_TOKEN` of at least 32 bytes. `LISTEN_ADDRESS` defaults to loopback. Only the
verified Open WebUI bridge may supply the owner header and must present the internal
adapter credential. A header alone is never sufficient authorization. Open WebUI
checks the stored OIDC subject. The community Discord adapter has no research/API
credential or owner bridge route. Keep tokens and database credentials outside Git.

The API caps its pool at four connections per replica; two replicas reserve
eight. Temporal reserves 32 across its two database roles. The current preview
adds one dispatcher, one research service and one proactive process at two
connections each, for 14 connections under `agent_platform_runtime`'s limit of 20.
The one-replica Discord adapter adds two when enabled, bringing the total to 16.
Future services must fit both that per-role limit and the overall 60-connection envelope, including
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

This local fixture harness marks its reports `test_only`. Real mode instead
requires bounded public source-reference records and labels output unverified;
model-produced findings and critic approval do not establish trustworthy source
evidence. The fixture harness qualifies orchestration and recovery, not research
quality.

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

The proactive durability suite starts isolated PostgreSQL, checks duplicate/overlap
admission and pause/delete races, then exercises the actual Temporal Schedule API
and worker restart when the pinned Temporal CLI is available. It also tests owner
HTTP lifecycle and inbox controls. Run it with:

```sh
nix-shell scripts/ai/agent-platform/dev/shell.nix --run 'apps/agent-platform/crates/proactive/tests/run-local.sh'
```

These local fixtures do not send Discord messages or call live research tools.

[default.nix](../apps/agent-platform/default.nix) builds the application and OCI
image from the locked Cargo dependencies and pinned Nixpkgs. The published preview
digest is recorded above; future source changes require a new tested image and
its actual immutable digest before rollout.

## Remaining production gates

The new paths are implemented and locally tested; production promotion and live
acceptance still require:

1. Qualify real role invocation, public-tool behavior, long runs and exact report
   publication. Record direct research, proactive schedule/inbox, Discord and owner
   browser results for the selected image, not a previous synthetic image.
2. Add independently captured source evidence, semantic/citation validation and
   production RGW artifact storage. Public URL shape checks and model-reported
   references do not prove source support. PostgreSQL immutable receipts bind the
   exact draft but do not resolve this evidence boundary.
3. Extend fault injection across Temporal acceptance/outbox commit, multiple
   replicas, serving outages and Discord reply ambiguity. Preserve uncertain
   outcomes; timeouts and lease expiry do not prove remote termination.
4. Route all inference through the shared admission proxy with authenticated
   interactive/background identity, then qualify chat latency under load. The
   proxy is implemented but not part of the current application rollout.
5. Complete explicit memory retrieval/editing and remaining Rust tool-service
   replacements as separate features. Keep scheduled delivery confined to the
   owner inbox; no autonomous cluster/account writes are authorized by a schedule.
6. Test backup restoration, owner/non-owner sessions and a full OIDC login cycle.
   Retain old workflows/sessions until behavior parity and recovery acceptance
   pass.

GitOps reconciles explicitly authorized workloads and credentials. Requested runs,
reports, schedules, inbox items and memories are real database writes. Discord
replies only to accepted messages in its configured scope; it is not a scheduled outbound delivery
channel.

## Temporal infrastructure


The Temporal Argo application is registered for the authorized preview. It serves
the real workflow/dispatcher and proactive tick worker in `agent-platform`.
Research roles are selected through the restricted invocation gateway; the local
fixture remains a separate testing option. Registration is not evidence that dependencies or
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


The v0.13.0 overlay implements the owner Research/Assistant layouts described
above. It includes live capability banners, run controls, unverified/test report
labels, memory management, schedules and inbox. Ordinary chat retains its existing
model-serving paths. The live v7 layout passed four theme/viewport checks with two
ready replicas, including its single-column Assistant layout and native Research
Globe icon. Assistant refreshes automatically. The separate live proactive smoke
above established one schedule/inbox path; layout checks do not establish research
quality or delivery behavior.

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
budget reserves room for later executor capacity. The selected rollout configures
four distinct public-research role Agents through the invocation gateway.
`LISTEN_ADDRESS` defaults to loopback port 8082. `TEST_MODE=true` marks fixture
artifacts; real mode requires bounded structured public source references and
adds an explicit unverified-research disclaimer. It does not independently fetch
or validate cited content, and reviewer approval is not factual verification.
No real fleet defaults are silently assumed.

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

Discord's [deployment configuration](../cluster/apps/ai/agent-platform/discord/config.env)
selects guild `1571247565851336704` (Ryan's Homelab), channel
`1571247566530674720`, role `1571426139048513569` and Agent `platform-discord`.
Any non-bot member in that approved guild/channel may invoke it by mentioning the
bot or configured role. The role mention is an invocation trigger, not a role
membership requirement. Other guilds, unlisted channels, bots and webhooks are
rejected. DMs default to disabled; enabling them requires explicit user and
one-to-one channel allowlists. The privileged Message Content intent is required.

The [community Agent](../cluster/apps/ai/kagent/agent-platform-roles/discord.yaml)
explains shared service URLs and access/enrollment steps from its maintained guide.
Its bounded MCP allowlist contains only `cluster_overview`, `list_workloads`,
`storage_health` and `resource_usage`; current-status answers must use fresh tool
results. Workload readiness does not establish login, ingress or playback.
The Agent has no shell, logs, secrets, account-management, research or mutation
tools. It cannot grant application access, run owner research or modify the
cluster. Discord membership is not application authorization, and supplied
author attribution confers no administrative authority.

The adapter receives its bot token, application database role and restricted
invocation token; it receives no research-service or owner-API credential.
Migration [0008](../apps/agent-platform/migrations/0008_discord_context.sql) records
the context revision on each accepted event. `DISCORD_CONTEXT_REVISION=community-v1`
uses a fresh per-channel session, keeping previous owner-assistant context out of
new community turns. Existing operations retain their original revision/session
for reconciliation; changing context does not discard in-flight operations.

The owner has stored the bot token in Vault
`kv/apps/ai/agent-platform-discord`, property `token`. The ExternalSecret projects
it into the bot namespace; values must never appear in Git, documentation or
logs. `DISCORD_ENABLED=true` on the API advertises configured availability only.
REST bot authentication, guild membership and channel visibility have passed.
Gateway READY is established on the new community backend; the owner-confirmed
reply predates that expansion. The live A2A probe above established fresh status
tool use and the access-guide answer. Community Discord admission, role mentions,
shared channel context and negative guild/channel cases remain separate live gates.

Accepted events are committed before work, deduplicated by Discord event ID and
bounded to 64 queued/in-flight events per channel. Leased workers reconcile
persisted A2A sessions/tasks without blind resend, preserve one active conversation
turn per channel and release fenced permits only after confirmed termination or
explicit rejection. Expired worker leases allow observation to resume; they do
not prove that upstream work stopped. Replies are recorded before sending. A lost
Discord send acknowledgement becomes `delivery_status=uncertain` and is not
silently retransmitted, avoiding duplicate replies at the cost of requiring
operator reconciliation. Conversation records contain private text; qualify
retention and access controls before expanding use.

## Invocation gateway trust

Clients present projected ServiceAccount tokens for audience `kagent-invocation`
to the TLS gateway at
`agent-platform-invocation.agent-platform.svc.cluster.local:8443`. The gateway
uses Kubernetes TokenReview on every call. It requires an authenticated result
with the expected audience and a nonempty UID, then requires the verified subject
to match the JWT subject seen by the controller. `INVOCATION_ROLES` binds the
research service account to its four exact role Agents and the Discord account
to its one Agent.

Only the required gRPC-Web session/task methods are forwarded. The gateway
validates Agent/context/message IDs, bounds bodies, strips caller proxy identity
headers and metadata, and forwards the verified bearer credential. Unknown RPCs
and roles are denied. It is a workload identity boundary, not a browser login
mechanism or a factual-research validator. No automatic mutation retries are
introduced by the gateway.

The gateway-to-controller hop is private HTTP on port 8083. The community Discord
adapter has no owner-API route or credential. Namespace NetworkPolicies and the
controller's trusted-proxy configuration are therefore part of the boundary.
TLS on the gateway alone does not secure those downstream hops or authorize
arbitrary controller APIs. Local TLS/TokenReview tests exercise these filters.
The direct research run and Discord community A2A probe establish positive deployed
invocation paths; negative-role tests remain a separate live acceptance gate.

Current application pool caps are API 8, dispatcher 2, research 2 and proactive 2;
Discord adds 2 when enabled, for 16 under the runtime role's limit of 20. The
invocation gateway uses no PostgreSQL pool, and the model proxy is not enabled.
Temporal reserves 32 across its two store roles. Keep operational sessions,
migrations, rollouts and any future replica/pool changes inside both the role
limits and the overall connection envelope.
