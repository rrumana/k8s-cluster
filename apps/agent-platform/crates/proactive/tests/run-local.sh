#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../.."
mkdir -p "$HOME/.cache/agent-platform"
proactive_test_root=$(mktemp -d "$HOME/.cache/agent-platform/proactive-tests.XXXXXX")
cleanup() {
  pg_ctl -D "$proactive_test_root/pg" -m immediate stop >/dev/null 2>&1 || true
  python3 - "$proactive_test_root" <<'PY'
from pathlib import Path
import shutil,sys
path=Path(sys.argv[1])
if path.name.startswith('proactive-tests.'):
    shutil.rmtree(path)
PY
}
trap cleanup EXIT
initdb -D "$proactive_test_root/pg" --auth=trust --no-locale >/dev/null
pg_ctl -D "$proactive_test_root/pg" -l "$proactive_test_root/pg.log" -o "-k $proactive_test_root -h '' -p 15457" start >/dev/null
export TEST_DATABASE_URL="postgresql:///postgres?host=$proactive_test_root&port=15457"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$HOME/.cache/agent-platform-proactive-target}"
export CARGO_PROFILE_DEV_DEBUG=0
export CARGO_PROFILE_TEST_DEBUG=0
export CARGO_INCREMENTAL=0
cargo test -p agent-proactive --test durability --locked -- --ignored
if command -v temporal >/dev/null 2>&1; then
  export TEMPORAL_CLI="$(command -v temporal)"
  cargo test -p agent-proactive --test temporal --locked -- --ignored
fi
cargo build -p agent-api --locked
python3 crates/api/tests/proactive_http.py "$CARGO_TARGET_DIR/debug/agent-api"
