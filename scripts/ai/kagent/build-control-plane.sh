#!/usr/bin/env bash
set -euo pipefail
# Build the pinned controller/UI overlay. Registry publication is a separate step.
repo_root="$(git rev-parse --show-toplevel)"
build_root="${1:?Supply a new dedicated build directory}"
mkdir -p "$build_root"
git clone --filter=blob:none https://github.com/kagent-dev/kagent.git "$build_root/kagent"
git -C "$build_root/kagent" checkout --detach a08cde76ad6482dd758a4220b14213d79185ac30
git -C "$build_root/kagent" apply "$repo_root/cluster/apps/ai/kagent/images/control-plane/repair.patch"
(
  cd "$build_root/kagent/go"
  CGO_ENABLED=0 GOTOOLCHAIN=go1.27.3 go build -trimpath \
    -ldflags '-X github.com/kagent-dev/kagent/go/core/internal/version.Version=1.0.0 -X github.com/kagent-dev/kagent/go/core/internal/version.GitCommit=a08cde76ad6482dd758a4220b14213d79185ac30+research-recovery' \
    -o "$build_root/controller" ./core/cmd/controller
)
(
  cd "$build_root/kagent/ui"
  corepack yarn install --immutable
  corepack yarn test --run
  corepack yarn lint
  corepack yarn build
)
# Do not publish the development mock service worker.
python3 - "$build_root/kagent/ui/dist/mockServiceWorker.js" <<'PY'
from pathlib import Path
import sys
Path(sys.argv[1]).unlink(missing_ok=True)
PY
tar --sort=name --mtime=@1 --owner=0 --group=0 --numeric-owner \
  --transform='s,^,usr/share/nginx/html/,' \
  -C "$build_root/kagent/ui/dist" -cf "$build_root/ui-layer.tar" .
printf 'Controller binary: %s\nUI layer: %s\n' "$build_root/controller" "$build_root/ui-layer.tar"
