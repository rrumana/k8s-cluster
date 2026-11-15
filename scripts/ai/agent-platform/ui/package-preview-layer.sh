#!/usr/bin/env bash
set -euo pipefail
# Build a deterministic overlay layer after prepare.sh and the upstream frontend build.
# This writes a local tarball only; publishing is intentionally a separate step.
if [[ $# != 2 ]]; then echo "Usage: $0 PREPARED_SOURCE NEW_LAYER_TAR" >&2; exit 2; fi
source_dir=$(realpath "$1")
output=$2
[[ ! -e "$output" ]] || { echo 'Output must not already exist' >&2; exit 2; }
repo_root=$(git rev-parse --show-toplevel)
test -f "$source_dir/build/index.html"
test -f "$source_dir/backend/open_webui/main.py"
rg -q "app.include_router\(agent_platform.router, prefix='/api/agent-platform-bridge'" "$source_dir/backend/open_webui/main.py"
mkdir -p "$(dirname "$output")"
work=$(mktemp -d "$(dirname "$output")/layer.XXXXXXXX")
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$work"' EXIT
mkdir -p "$work/app/build" "$work/app/backend/open_webui/routers"
cp -a "$source_dir/build/." "$work/app/build/"
# Overlayfs whiteout makes this complete frontend replace, not merge with, upstream.
touch "$work/app/build/.wh..wh..opq"
cp "$source_dir/backend/open_webui/main.py" "$work/app/backend/open_webui/main.py"
cp "$repo_root/cluster/apps/ai/agent-platform/ui/bridge.py" "$work/app/backend/open_webui/routers/agent_platform.py"
find "$work" -type d -exec chmod 0755 {} +
find "$work" -type f -exec chmod 0644 {} +
tar --sort=name --mtime=@1 --owner=0 --group=0 --numeric-owner -C "$work" -cf "$output" .
printf 'Prepared layer: %s\n' "$output"
