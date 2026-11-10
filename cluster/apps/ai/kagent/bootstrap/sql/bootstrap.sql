-- Run once per credential revision, against the NEW kagent database only.
-- No password enters argv, stdout, or PostgreSQL statement/error logging.
\set ON_ERROR_STOP on
SELECT current_database() = 'kagent' AS correct_database \gset
\if :correct_database
\else
  \quit 2
\endif
\set kagent_schema kagent
\set kagent_owner_role kagent_owner
\set kagent_owner_user kagent_owner_user
\set kagent_readwrite_role kagent_readwrite
\set kagent_readwrite_user kagent_readwrite_user
\getenv kagent_owner_password KAGENT_OWNER_PASSWORD
\getenv kagent_readwrite_password KAGENT_READWRITE_PASSWORD
\ir kagent-setup.sql
\set substrate_schema substrate
\set substrate_owner_role substrate_owner
\set substrate_owner_user substrate_owner_user
\set substrate_readwrite_role substrate_readwrite
\set substrate_readwrite_user substrate_readwrite_user
\getenv substrate_owner_password SUBSTRATE_OWNER_PASSWORD
\getenv substrate_readwrite_password SUBSTRATE_READWRITE_PASSWORD
\ir substrate-setup.sql
ALTER ROLE kagent_owner_user CONNECTION LIMIT 4;
ALTER ROLE kagent_readwrite_user CONNECTION LIMIT 20;
ALTER ROLE substrate_owner_user CONNECTION LIMIT 8;
ALTER ROLE substrate_readwrite_user CONNECTION LIMIT 32;
REVOKE ALL ON DATABASE kagent FROM PUBLIC;
GRANT CONNECT ON DATABASE kagent TO kagent_owner_user, kagent_readwrite_user,
  substrate_owner_user, substrate_readwrite_user;
CREATE SCHEMA IF NOT EXISTS extensions AUTHORIZATION postgres;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
GRANT USAGE ON SCHEMA extensions TO kagent_owner, kagent_readwrite;
