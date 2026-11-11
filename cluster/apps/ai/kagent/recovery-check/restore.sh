#!/bin/sh
set -eu
umask 077
mkdir -p /work/data
initdb -D /work/data --auth-local=trust --auth-host=reject --encoding=UTF8 --no-locale >/work/init.log
pg_ctl -D /work/data -l /work/server.log -o "-c listen_addresses='' -c unix_socket_directories=/work -c max_connections=10 -c shared_buffers=32MB" -w start
trap 'pg_ctl -D /work/data -m fast -w stop' EXIT
psql -X -v ON_ERROR_STOP=1 -h /work -d postgres <<'SQL'
CREATE ROLE kagent_owner NOLOGIN NOINHERIT;
CREATE ROLE kagent_readwrite NOLOGIN NOINHERIT;
CREATE ROLE substrate_owner NOLOGIN NOINHERIT;
CREATE ROLE substrate_readwrite NOLOGIN NOINHERIT;
CREATE ROLE kagent_owner_user NOLOGIN NOINHERIT;
CREATE ROLE kagent_readwrite_user NOLOGIN NOINHERIT;
CREATE ROLE substrate_owner_user NOLOGIN NOINHERIT;
CREATE ROLE substrate_readwrite_user NOLOGIN NOINHERIT;
GRANT kagent_owner TO kagent_owner_user;
GRANT kagent_readwrite TO kagent_readwrite_user;
GRANT substrate_owner TO substrate_owner_user;
GRANT substrate_readwrite TO substrate_readwrite_user;
SQL
createdb -h /work restored
printf 'READY_FOR_ENCRYPTED_SCRATCH_INPUT\n'
while [ ! -e /work/input.ready ]; do sleep 1; done
pg_restore --exit-on-error -h /work -d restored /work/input.dump > /work/restore.log 2>&1
psql -X -Atq -v ON_ERROR_STOP=1 -h /work -d restored -f /app/verify.sql
printf 'INDEPENDENT_RESTORE_VERIFIED\n'
