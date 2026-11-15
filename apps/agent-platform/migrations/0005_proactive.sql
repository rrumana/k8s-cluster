-- Public-brief recurring research. Tombstones fence late Temporal deliveries.
CREATE TABLE proactive_schedules (
  id uuid PRIMARY KEY,
  owner text NOT NULL,
  create_key text NOT NULL,
  request jsonb NOT NULL,
  name text NOT NULL,
  interval_seconds integer NOT NULL CHECK(interval_seconds BETWEEN 900 AND 2678400),
  state text NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','deleted')),
  version bigint NOT NULL DEFAULT 1,
  synced_version bigint NOT NULL DEFAULT 0,
  sync_error text,
  next_action_at timestamptz,
  last_run_id uuid REFERENCES runs(id),
  last_admitted_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(owner,create_key)
);
CREATE INDEX proactive_schedule_sync ON proactive_schedules(updated_at) WHERE synced_version <> version;
CREATE TABLE proactive_schedule_requests (
  owner text NOT NULL,
  idempotency_key text NOT NULL,
  schedule_id uuid NOT NULL REFERENCES proactive_schedules(id),
  request jsonb NOT NULL,
  response jsonb NOT NULL,
  PRIMARY KEY(owner,idempotency_key)
);
CREATE TABLE proactive_firings (
  schedule_id uuid NOT NULL REFERENCES proactive_schedules(id),
  firing_key text NOT NULL,
  run_id uuid NOT NULL UNIQUE REFERENCES runs(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(schedule_id,firing_key)
);
CREATE TABLE proactive_inbox (
  id uuid PRIMARY KEY,
  owner text NOT NULL,
  schedule_id uuid NOT NULL REFERENCES proactive_schedules(id),
  run_id uuid NOT NULL UNIQUE REFERENCES runs(id),
  artifact_id uuid REFERENCES research_artifacts(id),
  title text NOT NULL,
  status text NOT NULL CHECK(status IN ('completed','failed','cancelled')),
  test_only boolean NOT NULL,
  read_at timestamptz,
  dismissed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX proactive_inbox_owner ON proactive_inbox(owner,created_at DESC) WHERE dismissed_at IS NULL;
