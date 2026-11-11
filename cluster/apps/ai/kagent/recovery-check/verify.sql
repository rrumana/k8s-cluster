SELECT json_build_object(
 'session_present', EXISTS(SELECT 1 FROM kagent.session WHERE id='01a1c910-ef88-7bab-b94b-e34a3412391d'),
 'tasks', (SELECT json_agg(json_build_object('id',id,'state',state,'sha256',encode(sha256(data),'hex')) ORDER BY id) FROM kagent.session_task WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c910-ef88-7bab-b94b-e34a3412391d')),
 'event_count', (SELECT count(*) FROM kagent.session_task_event WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c910-ef88-7bab-b94b-e34a3412391d')),
 'event_sha256', (SELECT encode(sha256(convert_to(string_agg(encode(sha256(data),'hex'),'' ORDER BY sequence),'UTF8')),'hex') FROM kagent.session_task_event WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c910-ef88-7bab-b94b-e34a3412391d')),
 'schemas', (SELECT json_agg(schema_name ORDER BY schema_name) FROM information_schema.schemata WHERE schema_name IN ('kagent','substrate'))
);

SELECT json_build_object(
 'memory_rows', (SELECT json_agg(json_build_object('id',id,'content_sha256',encode(sha256(convert_to(content,'UTF8')),'hex'),'expires_at',expires_at,'created_at',created_at) ORDER BY id) FROM kagent.memory WHERE agent_name='kagent/memory-check-a'),
 'memory_table_owner', (SELECT tableowner FROM pg_tables WHERE schemaname='kagent' AND tablename='memory'),
 'memory_rls', (SELECT relrowsecurity FROM pg_class WHERE oid='kagent.memory'::regclass),
 'retention_policies', (SELECT json_agg(policyname ORDER BY policyname) FROM pg_policies WHERE schemaname='kagent' AND tablename='memory')
);
SET ROLE kagent_readwrite;
SELECT json_build_object(
 'expired_visible_to_runtime', (SELECT count(*) FROM kagent.memory WHERE id='qualification-expired-20261111'),
 'valid_synthetic_memories', (SELECT count(*) FROM kagent.memory WHERE agent_name='kagent/memory-check-a')
);
RESET ROLE;
