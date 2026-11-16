-- Terminal observation is recorded once, alongside the terminal transition.
-- Existing updated_at values may have been rewritten by later cancellation, so
-- legacy rows deliberately remain NULL and use conservative legacy accounting.
ALTER TABLE agent_operations ADD COLUMN terminal_observed_at timestamptz;

CREATE FUNCTION preserve_operation_terminal_observation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.terminal_observed_at IS NOT NULL AND NEW.terminal_observed_at IS DISTINCT FROM OLD.terminal_observed_at THEN
    RAISE EXCEPTION 'terminal observation time is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER agent_operations_terminal_observation_immutable
  BEFORE UPDATE ON agent_operations FOR EACH ROW EXECUTE FUNCTION preserve_operation_terminal_observation();
