#!/bin/sh
set -eu
umask 077
mkdir -p /work/data
initdb -D /work/data --auth-local=trust --auth-host=reject --encoding=UTF8 --no-locale >/work/init.log
pg_ctl -D /work/data -l /work/server.log -o "-c listen_addresses='' -c unix_socket_directories=/work -c max_connections=10 -c shared_buffers=32MB" -w start
trap 'pg_ctl -D /work/data -m fast -w stop' EXIT
export PGHOST=/work PGDATABASE=postgres
psql -X -v ON_ERROR_STOP=1 -f /app/setup.sql >/work/setup.log
psql -X -v ON_ERROR_STOP=1 -f /policy/policy.sql >/work/policy.log 2>&1
psql -X -v ON_ERROR_STOP=1 -f /app/check.sql >/work/check.log
printf 'STRICT_MEMORY_EXPIRY_CHECK_PASSED\n'
