-- Columns required by the conservative A2A executor. The request body is not
-- stored here; a retry must reproduce it exactly and match request_sha256.
ALTER TABLE agent_operations
  ADD COLUMN agent_namespace text NOT NULL,
  ADD COLUMN agent_name text NOT NULL,
  ADD COLUMN request_sha256 bytea NOT NULL CHECK (octet_length(request_sha256) = 32),
  ADD COLUMN permit_pool text,
  ADD COLUMN permit_slot smallint,
  ADD COLUMN permit_generation bigint,
  ADD COLUMN terminal_result_ref text,
  ADD COLUMN cancel_requested boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT operation_permit_complete CHECK (
    (permit_pool IS NULL AND permit_slot IS NULL AND permit_generation IS NULL)
    OR (permit_pool = 'a2a' AND permit_slot IS NOT NULL AND permit_generation IS NOT NULL)
  );
-- submitted is a permanent claim before the upstream write. It must never be
-- reclaimed for sending based on time or lease expiry; reconcile it instead.
