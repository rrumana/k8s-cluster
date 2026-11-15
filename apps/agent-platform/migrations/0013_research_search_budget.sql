CREATE TABLE research_search_budgets (
  operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),
  run_id uuid NOT NULL REFERENCES runs(id),
  actor_uid text CHECK (actor_uid IS NULL OR octet_length(actor_uid) BETWEEN 1 AND 256),
  search_limit integer NOT NULL CHECK (search_limit BETWEEN 1 AND 512),
  used integer NOT NULL DEFAULT 0 CHECK (used >= 0 AND used <= search_limit)
);

CREATE TABLE research_mcp_sessions (
  id uuid PRIMARY KEY,
  operation_id uuid NOT NULL REFERENCES research_search_budgets(operation_id),
  actor_uid text NOT NULL CHECK (octet_length(actor_uid) BETWEEN 1 AND 256)
);

-- Once admitted, an uncertain call is never automatically forwarded again.
CREATE TABLE research_search_requests (
  operation_id uuid NOT NULL REFERENCES research_search_budgets(operation_id),
  mcp_session_id uuid NOT NULL REFERENCES research_mcp_sessions(id),
  request_id text NOT NULL CHECK (octet_length(request_id) <= 256),
  request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
  response jsonb,
  PRIMARY KEY (operation_id, mcp_session_id, request_id)
);
