CREATE ROLE kagent_owner NOLOGIN;
CREATE ROLE kagent_readwrite NOLOGIN;
CREATE SCHEMA kagent AUTHORIZATION kagent_owner;
SET ROLE kagent_owner;
CREATE TABLE kagent.memory (id text PRIMARY KEY,agent_name text,user_id text,content text,created_at timestamptz,expires_at timestamptz,access_count bigint DEFAULT 0);
GRANT USAGE ON SCHEMA kagent TO kagent_readwrite;
GRANT SELECT,INSERT,UPDATE,DELETE ON kagent.memory TO kagent_readwrite;
