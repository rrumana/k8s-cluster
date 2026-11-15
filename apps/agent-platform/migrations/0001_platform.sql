CREATE TABLE runs (
  id uuid PRIMARY KEY,
  owner text NOT NULL,
  idempotency_key text NOT NULL,
  request jsonb NOT NULL,
  state jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(owner, idempotency_key)
);
CREATE INDEX runs_owner_created ON runs(owner, created_at DESC);
CREATE TABLE run_events (
  sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  kind text NOT NULL,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX run_events_cursor ON run_events(run_id, sequence);
CREATE TABLE commands (
  run_id uuid NOT NULL REFERENCES runs(id),
  idempotency_key text NOT NULL,
  payload jsonb NOT NULL,
  result jsonb NOT NULL,
  PRIMARY KEY(run_id, idempotency_key)
);
-- Transactional dispatch prevents a committed run from being lost between DB/API
-- and Temporal. A dispatcher must acknowledge only after acceptance/reconciliation.
CREATE TABLE outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  operation text NOT NULL,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  delivered_at timestamptz
);
CREATE INDEX pending_outbox ON outbox(id) WHERE delivered_at IS NULL;
CREATE TABLE agent_operations (
  id uuid PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  step_key text NOT NULL,
  session_request_id text NOT NULL UNIQUE,
  session_id text,
  message_id text NOT NULL UNIQUE,
  task_id text,
  agent_revision text,
  status text NOT NULL CHECK(status IN ('prepared','submitted','uncertain','running','cancelling','completed','cancelled','failed')),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(run_id,step_key)
);
CREATE TABLE memories (
  id uuid PRIMARY KEY,
  owner text NOT NULL,
  scope text NOT NULL CHECK(scope IN ('public','private')),
  content text NOT NULL,
  provenance jsonb NOT NULL,
  confirmed boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz,
  CHECK ((confirmed AND expires_at IS NULL) OR (NOT confirmed AND expires_at IS NOT NULL AND expires_at <= created_at + interval '30 days'))
);
CREATE INDEX memories_search ON memories USING gin(to_tsvector('english',content));
-- Permits do not expire automatically. A reconciler must confirm termination or
-- wait through the upstream execution deadline before reclaiming an orphan.
CREATE TABLE permits (
  pool text NOT NULL CHECK(pool IN ('a2a','inference')),
  slot smallint NOT NULL CHECK(slot BETWEEN 0 AND 15),
  holder uuid,
  generation bigint NOT NULL DEFAULT 0,
  class text CHECK(class IN ('interactive','background')),
  deadline timestamptz,
  PRIMARY KEY(pool,slot),
  CHECK (holder IS NULL OR (class IS NOT NULL AND deadline IS NOT NULL)),
  CHECK (pool <> 'inference' OR slot < 14 OR class IS DISTINCT FROM 'background')
);
INSERT INTO permits(pool,slot) SELECT pool,slot FROM unnest(ARRAY['a2a','inference']) pool CROSS JOIN generate_series(0,15) slot;
-- Retain only a request fingerprint after memory deletion, so a delayed retry
-- cannot recreate a deliberately deleted memory.
CREATE TABLE memory_requests (
  owner text NOT NULL,
  idempotency_key text NOT NULL,
  request_sha256 bytea NOT NULL,
  memory_id uuid NOT NULL,
  PRIMARY KEY(owner,idempotency_key)
);
