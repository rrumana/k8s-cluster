SELECT json_build_object(
 'session_present', EXISTS(SELECT 1 FROM kagent.session WHERE id='01a1c8f2-bc0a-7a1e-a03b-5260c7eeefd9'),
 'tasks', (SELECT json_agg(json_build_object('id',id,'state',state,'sha256',encode(sha256(data),'hex')) ORDER BY id) FROM kagent.session_task WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c8f2-bc0a-7a1e-a03b-5260c7eeefd9')),
 'event_count', (SELECT count(*) FROM kagent.session_task_event WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c8f2-bc0a-7a1e-a03b-5260c7eeefd9')),
 'event_sha256', (SELECT encode(sha256(convert_to(string_agg(encode(sha256(data),'hex'),'' ORDER BY sequence),'UTF8')),'hex') FROM kagent.session_task_event WHERE history_id=(SELECT history_id FROM kagent.session WHERE id='01a1c8f2-bc0a-7a1e-a03b-5260c7eeefd9')),
 'schemas', (SELECT json_agg(schema_name ORDER BY schema_name) FROM information_schema.schemata WHERE schema_name IN ('kagent','substrate'))
);
