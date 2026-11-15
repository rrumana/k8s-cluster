-- Existing reservations remain conservative and cannot be settled retroactively.
ALTER TABLE research_packet_budgets ADD COLUMN tokens_actual bigint NOT NULL DEFAULT 0 CHECK (tokens_actual >= 0);
ALTER TABLE research_turn_reservations ADD COLUMN reserved_tokens bigint CHECK (reserved_tokens IS NULL OR reserved_tokens >= 0);
ALTER TABLE research_turn_reservations ADD COLUMN reserved_input bigint CHECK (reserved_input IS NULL OR reserved_input >= 0);
ALTER TABLE research_turn_reservations ADD COLUMN reserved_output bigint CHECK (reserved_output IS NULL OR reserved_output >= 0);
CREATE TABLE research_turn_usage (
  operation_id uuid NOT NULL,
  turn_id uuid NOT NULL,
  prompt_tokens bigint NOT NULL CHECK (prompt_tokens >= 0),
  output_tokens bigint NOT NULL CHECK (output_tokens >= 0),
  total_tokens bigint NOT NULL CHECK (total_tokens = prompt_tokens + output_tokens),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (operation_id,turn_id),
  FOREIGN KEY (operation_id,turn_id) REFERENCES research_turn_reservations(operation_id,turn_id)
);
CREATE TRIGGER research_turn_usage_immutable BEFORE UPDATE OR DELETE ON research_turn_usage
  FOR EACH ROW EXECUTE FUNCTION research_immutable();
ALTER TABLE research_reviews ADD COLUMN coverage jsonb;
