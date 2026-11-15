ALTER TABLE agent_operations ADD COLUMN instruction_revision bigint;

-- Local qualification artifact store. Production RGW/evidence validation remains gated.
CREATE TABLE research_artifacts (
  id uuid PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  kind text NOT NULL CHECK (kind IN ('draft','report')),
  content jsonb NOT NULL,
  digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
  test_only boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX research_artifacts_run ON research_artifacts(run_id,created_at);
CREATE TABLE research_phase_receipts (
  run_id uuid NOT NULL REFERENCES runs(id),
  idempotency_key text NOT NULL,
  request jsonb NOT NULL,
  response jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(run_id,idempotency_key)
);
CREATE TABLE research_reviews (
  draft_id uuid NOT NULL REFERENCES research_artifacts(id),
  review_operation_id uuid NOT NULL REFERENCES agent_operations(id),
  brief_hash text NOT NULL,
  draft_digest text NOT NULL,
  approved boolean NOT NULL,
  feedback jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(draft_id,review_operation_id)
);
-- A tombstone also fences cancellation initiated by workflow timeout, before the
-- API's result projector has written a terminal run state.
CREATE TABLE research_cancellations (
  run_id uuid PRIMARY KEY REFERENCES runs(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION research_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'research records are immutable';
END $$;
CREATE TRIGGER research_artifacts_immutable BEFORE UPDATE OR DELETE ON research_artifacts
  FOR EACH ROW EXECUTE FUNCTION research_immutable();
CREATE TRIGGER research_reviews_immutable BEFORE UPDATE OR DELETE ON research_reviews
  FOR EACH ROW EXECUTE FUNCTION research_immutable();
CREATE FUNCTION research_receipt_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'phase receipts are immutable'; END IF;
  IF NEW.run_id <> OLD.run_id OR NEW.idempotency_key <> OLD.idempotency_key
    OR NEW.request <> OLD.request OR NEW.created_at <> OLD.created_at
    OR (OLD.response IS NOT NULL AND NEW.response IS DISTINCT FROM OLD.response)
  THEN RAISE EXCEPTION 'phase receipts are immutable'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER research_receipts_immutable BEFORE UPDATE OR DELETE ON research_phase_receipts
  FOR EACH ROW EXECUTE FUNCTION research_receipt_immutable();
