-- Merge into agent-platform migrations before enabling the adapter. Keep event
-- payloads private and apply the same backup/retention controls as conversations.
CREATE TABLE discord_sessions (
  channel_id text PRIMARY KEY,
  session_request_id text NOT NULL UNIQUE,
  session_id text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE discord_events (
  event_id text PRIMARY KEY,
  channel_id text NOT NULL,
  kind text NOT NULL CHECK(kind IN ('conversation', 'research')),
  payload text NOT NULL,
  task_id text,
  permit_holder uuid,
  permit_slot smallint,
  permit_generation bigint,
  status text NOT NULL CHECK(status IN ('accepted', 'submitted', 'uncertain', 'completed', 'rejected')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
