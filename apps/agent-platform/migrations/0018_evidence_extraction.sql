-- Tool-free extraction has its own durable operation and immutable input. It
-- attributes evidence to the original packet, without creating a research slice.
CREATE TABLE research_extractions (
  operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),
  source_operation_id uuid NOT NULL UNIQUE REFERENCES research_packet_operations(operation_id),
  input jsonb NOT NULL CHECK (jsonb_typeof(input) = 'object'),
  input_digest text NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
  reserved_input_tokens bigint NOT NULL CHECK (reserved_input_tokens >= 0),
  reserved_output_tokens bigint NOT NULL CHECK (reserved_output_tokens > 0),
  reserved_tokens bigint NOT NULL CHECK (reserved_tokens = reserved_input_tokens + reserved_output_tokens),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (operation_id <> source_operation_id),
  UNIQUE (operation_id, source_operation_id)
);
CREATE TRIGGER research_extractions_immutable BEFORE UPDATE OR DELETE ON research_extractions
  FOR EACH ROW EXECUTE FUNCTION research_immutable();

ALTER TABLE research_checkpoints ADD COLUMN extraction_operation_id uuid REFERENCES research_extractions(operation_id);
-- A linked checkpoint must belong to that extraction's original packet operation.
ALTER TABLE research_checkpoints ADD CONSTRAINT research_checkpoint_extraction_source
  FOREIGN KEY (extraction_operation_id, operation_id)
  REFERENCES research_extractions(operation_id, source_operation_id);
CREATE UNIQUE INDEX research_checkpoints_extraction_once
  ON research_checkpoints(extraction_operation_id) WHERE extraction_operation_id IS NOT NULL;
