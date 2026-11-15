-- Accepted findings are immutable and bound to the exact operation and ordered brief.
CREATE TABLE research_findings (
  operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  cycle smallint NOT NULL CHECK (cycle BETWEEN 1 AND 3),
  task text NOT NULL,
  finding jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_findings_revision ON research_findings(run_id, revision, cycle, operation_id);
CREATE TRIGGER research_findings_immutable BEFORE UPDATE OR DELETE ON research_findings
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- Once wrapping up starts, no new or unfinished research work can be accepted
-- for this exact revision/cycle. Owner cancellation remains a separate tombstone.
CREATE TABLE research_finalizations (
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  cycle smallint NOT NULL CHECK (cycle BETWEEN 1 AND 3),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(run_id, revision, cycle)
);
CREATE TRIGGER research_finalizations_immutable BEFORE UPDATE OR DELETE ON research_finalizations
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- Proposals are immutable and can only be applied to their exact base draft.
CREATE TABLE research_edit_proposals (
  id uuid PRIMARY KEY,
  operation_id uuid NOT NULL UNIQUE REFERENCES agent_operations(id),
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  cycle smallint NOT NULL CHECK (cycle BETWEEN 1 AND 3),
  base_draft_id uuid NOT NULL REFERENCES research_artifacts(id),
  base_digest text NOT NULL CHECK (base_digest ~ '^[0-9a-f]{64}$'),
  task text NOT NULL,
  context jsonb NOT NULL,
  patches jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_edit_proposals_revision ON research_edit_proposals(run_id, revision, cycle);
CREATE TRIGGER research_edit_proposals_immutable BEFORE UPDATE OR DELETE ON research_edit_proposals
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- Freeze the finalization response atomically; retries cannot observe a changing set.
CREATE TABLE research_finalization_manifests (
  run_id uuid NOT NULL,
  revision bigint NOT NULL,
  cycle smallint NOT NULL,
  response jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(run_id, revision, cycle),
  FOREIGN KEY(run_id, revision, cycle) REFERENCES research_finalizations(run_id, revision, cycle)
);
CREATE TRIGGER research_finalization_manifests_immutable BEFORE UPDATE OR DELETE ON research_finalization_manifests
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

-- A failed scoped edit is recorded so a writer fallback cannot silently omit it.
CREATE TABLE research_edit_failures (
  operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  cycle smallint NOT NULL CHECK (cycle BETWEEN 1 AND 3),
  base_draft_id uuid NOT NULL REFERENCES research_artifacts(id),
  task text NOT NULL,
  code text NOT NULL CHECK (code IN ('INVALID_AGENT_OUTPUT','EDIT_CONFLICT')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_edit_failures_revision ON research_edit_failures(run_id, revision, cycle);
CREATE TRIGGER research_edit_failures_immutable BEFORE UPDATE OR DELETE ON research_edit_failures
  FOR EACH ROW EXECUTE FUNCTION research_immutable();
