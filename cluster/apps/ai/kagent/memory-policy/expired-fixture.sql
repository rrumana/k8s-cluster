-- Only the operator's synthetic memory-check-a row is used; main agents are off.
BEGIN;
SET LOCAL ROLE kagent_owner;
INSERT INTO kagent.memory(id,agent_name,user_id,content,embedding,metadata,created_at,expires_at,access_count)
SELECT 'qualification-expired-20261111',agent_name,user_id,
 'Expired synthetic test: the maintenance mascot is Vermilion-Ibis-9821.',
 embedding,'{"qualification":"expired-20261111"}',NOW()-INTERVAL '31 days',NOW()-INTERVAL '1 day',99
FROM kagent.memory WHERE agent_name='kagent/memory-check-a' AND lower(content) LIKE '%bramble-7319%';
DO $$BEGIN
 IF (SELECT count(*) FROM kagent.memory WHERE id='qualification-expired-20261111')<>1 THEN RAISE EXCEPTION 'Expired sentinel not inserted'; END IF;
END$$;
SET LOCAL ROLE kagent_readwrite;
DO $$DECLARE changed integer;BEGIN
 IF EXISTS(SELECT 1 FROM kagent.memory WHERE id='qualification-expired-20261111') THEN RAISE EXCEPTION 'Expired sentinel visible to runtime';END IF;
 UPDATE kagent.memory SET expires_at=NOW()+INTERVAL '15 days' WHERE id='qualification-expired-20261111';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>0 THEN RAISE EXCEPTION 'Expired memory renewed';END IF;
END$$;
COMMIT;
SELECT 'LIVE_EXPIRED_MEMORY_HIDDEN_AND_RENEWAL_DENIED';
