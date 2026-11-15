CREATE TABLE research_clarifications (
  id uuid PRIMARY KEY,
  run_id uuid NOT NULL REFERENCES runs(id),
  revision bigint NOT NULL CHECK (revision > 0),
  questions jsonb NOT NULL CHECK (jsonb_typeof(questions) = 'array'),
  created_at timestamptz NOT NULL DEFAULT now(),
  answered_at timestamptz,
  answer text,
  UNIQUE(run_id, revision),
  CHECK ((answered_at IS NULL) = (answer IS NULL))
);
CREATE INDEX research_clarifications_pending ON research_clarifications(run_id,revision)
  WHERE answered_at IS NULL;
