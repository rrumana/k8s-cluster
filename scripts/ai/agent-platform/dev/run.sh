#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ "${1:-}" != --inside ]]; then
  if [[ $# -gt 1 || ($# -eq 1 && $1 != --keep) ]]; then
    echo "Usage: $0 [--keep]" >&2
    exit 2
  fi
  printf -v command 'bash %q --inside' "$here/run.sh"
  if [[ ${1:-} == --keep ]]; then command+=' --keep'; fi
  exec nix-shell "$here/shell.nix" --run "$command"
fi
repo=$(git -C "$here" rev-parse --show-toplevel)
export TMPDIR="$HOME/.cache/agent-platform/tmp"
mkdir -p "$TMPDIR"
cd "$repo/apps/agent-platform"
shift
exec python3 "$here/stack.py" "$@"
