#!/usr/bin/env bash
set -euo pipefail
# Prepare a build context without touching the working tree or publishing an image.
if [[ $# != 1 || -e $1 ]]; then
  printf 'Usage: %s NEW_BUILD_CONTEXT_DIRECTORY\n' "$0" >&2
  exit 2
fi
repo_root=$(git rev-parse --show-toplevel)
overlay="$repo_root/cluster/apps/ai/agent-platform/ui"
context=$1
mkdir -p "$context"
context=$(cd "$context" && pwd)
curl -fsSL https://github.com/open-webui/open-webui/archive/refs/tags/v0.13.0.tar.gz -o "$context/source.tar.gz"
printf '%s  %s\n' 2a15909991ed20ffa775adf0b95bbebc95ea3e50a55baca8836006a44c2dbd27 "$context/source.tar.gz" | sha256sum -c -
mkdir "$context/source"
tar -xzf "$context/source.tar.gz" --strip-components=1 -C "$context/source"
python3 "$repo_root/scripts/ai/agent-platform/ui/prepare.py" "$context/source" "$overlay"
cp "$overlay/Dockerfile" "$context/Dockerfile"
printf 'Build context ready: %s\n' "$context"
