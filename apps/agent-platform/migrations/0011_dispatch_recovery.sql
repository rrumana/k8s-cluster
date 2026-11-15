-- Sanitized dispatch classification only. Payloads and credentials stay out
-- of diagnostics; NULL includes operations created before this migration.
ALTER TABLE agent_operations ADD COLUMN dispatch_reason text
  CHECK (dispatch_reason IS NULL OR octet_length(dispatch_reason) <= 64);
