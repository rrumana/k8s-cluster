#!/usr/bin/env bash
set -euo pipefail
repo_root="$(git rev-parse --show-toplevel)"
build_dir="${1:?Supply a dedicated directory outside the checkout}"
pull_auth="${2:?Supply a protected registry auth file}"
mkdir -p "$build_dir"
# Skopeo's signature policy is independent of HTTPS verification. The immutable
# source digest below, including its architecture manifest, is the input pin.
nix shell nixpkgs#skopeo -c skopeo --insecure-policy copy \
  --authfile "$pull_auth" --override-arch amd64 \
  docker://harbor.rcrumana.xyz/mirror/linuxserver/jellyfin@sha256:b7eabe1f098f4e850bfd63d6721369117195410a471db1a41748ab768b81a639 \
  "docker-archive:$build_dir/base.tar:jellyfin-base:12.4"
nix-build "$repo_root/scripts/media/eva/image.nix" \
  --arg baseArchive "$build_dir/base.tar" --no-out-link
