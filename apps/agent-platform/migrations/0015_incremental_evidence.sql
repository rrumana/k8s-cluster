-- A work packet owns its budget across all of its renewable sessions.
CREATE TABLE research_packet_budgets (
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  cycle integer NOT NULL CHECK (cycle > 0),
  packet_id text NOT NULL CHECK (octet_length(packet_id) BETWEEN 1 AND 256),
  search_limit integer NOT NULL CHECK (search_limit BETWEEN 1 AND 512),
  searches_used integer NOT NULL DEFAULT 0 CHECK (searches_used BETWEEN 0 AND search_limit),
  turn_limit integer NOT NULL CHECK (turn_limit > 0),
  turns_used integer NOT NULL DEFAULT 0 CHECK (turns_used BETWEEN 0 AND turn_limit),
  token_limit bigint NOT NULL CHECK (token_limit > 0),
  tokens_reserved bigint NOT NULL DEFAULT 0 CHECK (tokens_reserved BETWEEN 0 AND token_limit),
  PRIMARY KEY (run_id, revision, cycle, packet_id)
);

CREATE TABLE research_packet_operations (
  operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),
  run_id uuid NOT NULL,
  revision bigint NOT NULL,
  cycle integer NOT NULL,
  packet_id text NOT NULL,
  slice integer NOT NULL CHECK (slice >= 0),
  tool_admissions integer NOT NULL DEFAULT 0 CHECK (tool_admissions BETWEEN 0 AND 48),
  FOREIGN KEY (run_id, revision, cycle, packet_id)
    REFERENCES research_packet_budgets(run_id, revision, cycle, packet_id),
  UNIQUE (run_id, revision, cycle, packet_id, slice)
);

-- Reservations are never refunded. A duplicate turn UUID must replay the
-- original decision, not consume another turn or change the claimed bound.
CREATE TABLE research_turn_reservations (
  operation_id uuid NOT NULL REFERENCES research_packet_operations(operation_id),
  turn_id uuid NOT NULL,
  request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
  response jsonb NOT NULL CHECK (jsonb_typeof(response) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (operation_id, turn_id)
);
CREATE TRIGGER research_turn_reservations_immutable BEFORE UPDATE OR DELETE ON research_turn_reservations
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- Tool telemetry stores only a request digest and bounded status, never query
-- text or model reasoning. It is scoped to a single authenticated operation.
CREATE TABLE research_tool_outcomes (
  id bigserial PRIMARY KEY,
  operation_id uuid NOT NULL REFERENCES research_packet_operations(operation_id),
  tool text NOT NULL,
  request_hash bytea NOT NULL CHECK (octet_length(request_hash)=32),
  outcome text NOT NULL CHECK (outcome IN ('ok','empty','error','passage')),
  error_code text CHECK (error_code IS NULL OR octet_length(error_code)<=128),
  retry_after_seconds integer CHECK (retry_after_seconds IS NULL OR retry_after_seconds BETWEEN 0 AND 86400),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_tool_outcomes_operation ON research_tool_outcomes(operation_id,id DESC);
CREATE TRIGGER research_tool_outcomes_immutable BEFORE UPDATE OR DELETE ON research_tool_outcomes
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- Copy passage bytes before returning a read to the agent: the upstream
-- document cache can evict its copy at any time.
CREATE TABLE research_passages (
  operation_id uuid NOT NULL REFERENCES research_packet_operations(operation_id),
  passage_id text NOT NULL CHECK (octet_length(passage_id) BETWEEN 1 AND 256),
  passage jsonb NOT NULL CHECK (jsonb_typeof(passage) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (operation_id, passage_id)
);
CREATE TRIGGER research_passages_immutable BEFORE UPDATE OR DELETE ON research_passages
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

CREATE TABLE research_checkpoints (
  id uuid PRIMARY KEY,
  operation_id uuid NOT NULL REFERENCES research_packet_operations(operation_id),
  content jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object'),
  digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_checkpoints_operation ON research_checkpoints(operation_id, created_at);
CREATE TRIGGER research_checkpoints_immutable BEFORE UPDATE OR DELETE ON research_checkpoints
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

CREATE TABLE research_snapshots (
  id uuid PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  content jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object'),
  digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER research_snapshots_immutable BEFORE UPDATE OR DELETE ON research_snapshots
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

CREATE TABLE research_snapshot_seals (
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL,
  cycle integer NOT NULL,
  snapshot_id uuid NOT NULL REFERENCES research_snapshots(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, revision, cycle, snapshot_id)
);
CREATE TRIGGER research_snapshot_seals_immutable BEFORE UPDATE OR DELETE ON research_snapshot_seals
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

ALTER TABLE research_reviews ADD COLUMN review_action text;
ALTER TABLE research_reviews ADD COLUMN review_issues jsonb;
