#!/usr/bin/env bash
set -euo pipefail
# Public upstream source and pinned Go dependencies; no registry credentials.
repo_root="$(git rev-parse --show-toplevel)"
build_root="${1:?Supply a dedicated build directory}"
mkdir -p "$build_root"
if [ ! -d "$build_root/kagent/.git" ]; then
  git clone --filter=blob:none https://github.com/kagent-dev/kagent.git "$build_root/kagent"
fi
git -C "$build_root/kagent" checkout --detach a08cde76ad6482dd758a4220b14213d79185ac30
git -C "$build_root/kagent" apply "$repo_root/cluster/apps/ai/kagent/images/research-runtime/hook.patch"
git -C "$build_root/kagent" apply "$repo_root/cluster/apps/ai/kagent/images/research-runtime/stream-recovery.patch"
cp "$repo_root"/cluster/apps/ai/kagent/images/research-runtime/*.go "$build_root/kagent/go/adk/pkg/agent/"
cp "$repo_root"/cluster/apps/ai/kagent/images/research-runtime/models/*.go "$build_root/kagent/go/adk/pkg/models/"
cd "$build_root/kagent/go"
GOTOOLCHAIN=go1.27.3 go test ./adk/pkg/agent ./adk/pkg/models -run 'TestResearch|TestCompaction' -count=1
CGO_ENABLED=0 GOTOOLCHAIN=go1.27.3 go build -trimpath -o "$build_root/research-runtime" ./adk/cmd
