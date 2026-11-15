#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
api_pid=''
cleanup() {
  if [[ -n "$api_pid" ]]; then kill "$api_pid" 2>/dev/null || true; wait "$api_pid" 2>/dev/null || true; fi
  pg_ctl -D "$work/pg" -m immediate stop >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
initdb -D "$work/pg" --auth=trust --no-locale >/dev/null
pg_ctl -D "$work/pg" -l "$work/pg.log" -o "-k $work -h '' -p 15439" start >/dev/null
export DATABASE_URL="postgresql:///postgres?host=$work&port=15439"
export BRIDGE_TOKEN=integration-test-token-not-a-production-secret
export OWNER_SUBJECT=test-owner
export LISTEN_ADDRESS=127.0.0.1:18080
cargo build -p agent-api
./target/debug/agent-api migrate
./target/debug/agent-api >"$work/api.log" 2>&1 &
api_pid=$!
for attempt in $(seq 1 50); do
  if curl -fsS http://127.0.0.1:18080/healthz >/dev/null; then break; fi
  sleep 0.1
done
python3 tests/api_integration.py
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -Atc "SELECT CASE WHEN count(*)=count(DISTINCT run_id) AND count(*)>0 THEN 'one dispatch per create: passed' ELSE 'FAILED' END FROM outbox WHERE operation='start'"

TEST_DATABASE_URL="$DATABASE_URL" cargo test -p agent-store --test admission -- --ignored
