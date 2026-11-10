# Deferred database bootstrap

This directory is a candidate and is not referenced by an Argo Application.
After the maintenance and platform gates pass, reconcile it as a dedicated
Application in `databases`. Never change the existing OpenWebUI database/schema.

The CNPG Database creates a retained `kagent` database owned by the existing
PostgreSQL administrator. The one-time, bounded Job mounts `pg-ai-superuser`
inside its existing namespace. Its transaction runs the two upstream 1.0.0 setup
scripts and creates separate owner/read-write group roles and NOINHERIT login
roles for kagent and Substrate. The login connection limits total 64; the actual
runtime pools must also be bounded and their surge budgets measured.

Create the four dedicated passwords at `kv/apps/ai/kagent-postgres` before
reconciling the ExternalSecret. The Job reads them from its environment rather
than command arguments. Statement and error-statement logging are disabled for
this administrator connection so password-bearing setup statements cannot enter
ordinary query logs. The Job verifies the target database and uses one transaction,
zero automatic retries, a deadline, and no mounted Kubernetes API token.

The target PostgreSQL image digest exactly matches the observed pg-ai image.
Isolated execution passed role-attribute, DML, DDL-denial, cross-schema denial,
and pgvector 0.8.6 checks. This does not qualify remote TLS, runtime migrations,
or recovery. Those checks remain required before admitting production traffic.

The Job is deliberately versioned and has no TTL: Argo must not continually
recreate an administrator task. Once verified, remove this Application's Job
and administrator credential projection through GitOps while retaining the
Database and ordinary runtime credentials. SQL or credential changes require an
explicitly reviewed new Job revision rather than an automatic restart loop.

Upstream SQL sources (unaltered):

- kagent v1.0.0 `go/core/pkg/postgressetup/setup.sql`
- Substrate v1.0.0 `pkg/postgressetup/setup.sql`
