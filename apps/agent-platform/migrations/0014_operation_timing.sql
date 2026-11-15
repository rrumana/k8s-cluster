-- Leave existing operation timing unknown; reconciliation timestamps are not starts.
ALTER TABLE agent_operations ADD COLUMN created_at timestamptz;
ALTER TABLE agent_operations ALTER COLUMN created_at SET DEFAULT now();
ALTER TABLE agent_operations ADD COLUMN started_at timestamptz;
