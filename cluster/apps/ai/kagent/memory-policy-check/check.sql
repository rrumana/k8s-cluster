SET ROLE kagent_readwrite;
INSERT INTO kagent.memory (id,created_at,expires_at,access_count) VALUES ('active',NOW(),NOW()+INTERVAL '90 days',0);
DO $$BEGIN
 IF (SELECT expires_at-created_at FROM kagent.memory WHERE id='active') <> INTERVAL '30 days' THEN RAISE EXCEPTION 'TTL not clamped';END IF;
END$$;
RESET ROLE;
SET ROLE kagent_owner;
INSERT INTO kagent.memory (id,created_at,expires_at,access_count) VALUES ('expired',NOW()-INTERVAL '31 days',NOW()-INTERVAL '1 day',99);
RESET ROLE;
SET ROLE kagent_readwrite;
DO $$DECLARE changed integer;BEGIN
 IF (SELECT count(*) FROM kagent.memory) <> 1 THEN RAISE EXCEPTION 'Expired row is visible';END IF;
 UPDATE kagent.memory SET expires_at=NOW()+INTERVAL '15 days',access_count=0 WHERE id='expired';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>0 THEN RAISE EXCEPTION 'Expired popular memory renewed';END IF;
 IF kagent.purge_expired_memory()<>1 THEN RAISE EXCEPTION 'Fixed cleanup did not purge expired row';END IF;
 IF (SELECT count(*) FROM kagent.memory WHERE id='active')<>1 THEN RAISE EXCEPTION 'Valid memory lost';END IF;
 DELETE FROM kagent.memory WHERE id='active';
 GET DIAGNOSTICS changed=ROW_COUNT;
 IF changed<>1 THEN RAISE EXCEPTION 'Owner-scoped runtime deletion failed';END IF;
END$$;
RESET ROLE;
SET ROLE kagent_owner;
DO $$BEGIN IF EXISTS(SELECT 1 FROM kagent.memory) THEN RAISE EXCEPTION 'Fixtures remain';END IF;END$$;
