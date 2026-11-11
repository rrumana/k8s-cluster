-- Homelab retention extension for kagent1.0.0; only the dedicated memory table.
-- Source migrations remain upstream-owned. Recheck these policies after upgrades.
BEGIN;
SET LOCAL ROLE kagent_owner;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';

CREATE OR REPLACE FUNCTION kagent.enforce_memory_lifetime()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $fn$
BEGIN
  IF TG_OP='UPDATE' THEN
    NEW.created_at := OLD.created_at;
  ELSE
    NEW.created_at := LEAST(COALESCE(NEW.created_at, NOW()), NOW());
  END IF;
  NEW.expires_at := LEAST(COALESCE(NEW.expires_at, NEW.created_at + INTERVAL '30 days'),
                         NEW.created_at + INTERVAL '30 days');
  RETURN NEW;
END
$fn$;
REVOKE ALL ON FUNCTION kagent.enforce_memory_lifetime() FROM PUBLIC;
DROP TRIGGER IF EXISTS enforce_memory_lifetime ON kagent.memory;
CREATE TRIGGER enforce_memory_lifetime BEFORE INSERT OR UPDATE ON kagent.memory
FOR EACH ROW EXECUTE FUNCTION kagent.enforce_memory_lifetime();

-- Clamp pre-policy entries too. No conversation/session tables are touched.
UPDATE kagent.memory SET expires_at=LEAST(COALESCE(expires_at,created_at+INTERVAL '30 days'),created_at+INTERVAL '30 days');
ALTER TABLE kagent.memory ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS memory_active_reads ON kagent.memory;
CREATE POLICY memory_active_reads ON kagent.memory FOR SELECT TO kagent_readwrite
USING (expires_at > NOW() AND expires_at <= created_at + INTERVAL '30 days');
DROP POLICY IF EXISTS memory_insert ON kagent.memory;
CREATE POLICY memory_insert ON kagent.memory FOR INSERT TO kagent_readwrite
WITH CHECK (created_at <= NOW() AND expires_at <= created_at + INTERVAL '30 days');
DROP POLICY IF EXISTS memory_update ON kagent.memory;
CREATE POLICY memory_update ON kagent.memory FOR UPDATE TO kagent_readwrite
USING (expires_at > NOW())
WITH CHECK (created_at <= NOW() AND expires_at <= created_at + INTERVAL '30 days');
DROP POLICY IF EXISTS memory_delete ON kagent.memory;
CREATE POLICY memory_delete ON kagent.memory FOR DELETE TO kagent_readwrite USING (true);

-- The runtime role can invoke one fixed cleanup, without seeing expired rows,
-- changing the cutoff, or obtaining owner credentials. Popular rows cannot renew.
CREATE OR REPLACE FUNCTION kagent.purge_expired_memory()
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $fn$
DECLARE removed bigint;
BEGIN
  DELETE FROM kagent.memory WHERE expires_at <= NOW();
  GET DIAGNOSTICS removed=ROW_COUNT;
  RETURN removed;
END
$fn$;
REVOKE ALL ON FUNCTION kagent.purge_expired_memory() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION kagent.purge_expired_memory() TO kagent_readwrite;
COMMIT;
