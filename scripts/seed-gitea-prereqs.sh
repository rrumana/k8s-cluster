#!/usr/bin/env bash
set -euo pipefail

HARBOR_HOST=${HARBOR_HOST:-harbor.rcrumana.xyz}
HARBOR_USERNAME=${HARBOR_USERNAME:-admin}
: "${HARBOR_PASSWORD:?Set HARBOR_PASSWORD to a Harbor account allowed to push thirdparty-charts and mirror}"

HARBOR_CHARTS_REPO="oci://${HARBOR_HOST}/thirdparty-charts"

# renovate: datasource=helm depName=gitea versioning=helm registryUrl=https://dl.gitea.com/charts/
GITEA_CHART_VERSION="12.7.0"
# renovate: datasource=helm depName=actions versioning=helm registryUrl=https://dl.gitea.com/charts/
ACTIONS_CHART_VERSION="0.1.3"

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing required command: $1" >&2
    exit 1
  }
}

mirror_image() {
  local source_image="$1"
  local destination_image="$2"
  local source_digest
  local destination_digest

  echo "  ${source_image} -> ${destination_image}"
  source_digest=$(crane digest "$source_image")
  crane copy "$source_image" "$destination_image"
  destination_digest=$(crane digest "$destination_image")
  if [[ "$destination_digest" != "$source_digest" ]]; then
    echo "digest verification failed for ${destination_image}: expected ${source_digest}, got ${destination_digest}" >&2
    exit 1
  fi
}

registry_login() {
  helm registry login "$HARBOR_HOST" \
    --username "$HARBOR_USERNAME" \
    --password-stdin <<<"$HARBOR_PASSWORD"

  crane auth login "$HARBOR_HOST" \
    --username "$HARBOR_USERNAME" \
    --password-stdin <<<"$HARBOR_PASSWORD"
}

need_cmd helm
need_cmd crane
need_cmd mktemp

work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"; unset HARBOR_PASSWORD' EXIT

registry_login

helm repo add gitea https://dl.gitea.com/charts/ --force-update >/dev/null
helm repo update gitea >/dev/null
helm pull gitea/gitea --version "$GITEA_CHART_VERSION" --destination "$work_dir"
helm pull gitea/actions --version "$ACTIONS_CHART_VERSION" --destination "$work_dir"

helm push "${work_dir}/gitea-${GITEA_CHART_VERSION}.tgz" "$HARBOR_CHARTS_REPO"
helm push "${work_dir}/actions-${ACTIONS_CHART_VERSION}.tgz" "$HARBOR_CHARTS_REPO"

source_images=(
  "docker.gitea.com/gitea:28.3.0-rootless@sha256:40c5a68a0463c0940e1ae32626c8300dd0572f3558e390073ad8379ca67c0e1d"
  "docker.gitea.com/runner:5.4.1@sha256:a19f8dd10e66398e77429806e4fe10587cc7e9bade450f069cf5ad525d8a2b5d"
  "docker.gitea.com/runner-images:ubuntu-latest@sha256:5b2160caf22a66bdd70da35cc92d0a44dfa84a43c7eecb88843feb3cf7b170f1"
  "docker.io/library/docker:29.9.3-dind-rootless@sha256:e3d0fa70055956693134873845b743bbe35b5199c68a52347032ae3e5dbac9a0"
  "docker.io/library/busybox:1.38.0@sha256:1cfa4e2b09e127b9c4ed43578d3f3c18e7d44ea47b9ea98475c0cbe9086525f8"
  "docker.io/bitnami/kubectl:latest@sha256:8919c149c2e3d6860e0143c117900e64d71395172aaef0e01e604bb98c8e7ce0"
  "docker.io/bitnami/valkey:latest@sha256:b3aab5a205bc332520ff7ae168c392d98c85f75840e409598dd814443f3cd27d"
  "docker.io/bitnami/valkey-sentinel:latest@sha256:86801058575132d33030de7bb5207344676344562b5254b547dcd8c64619b172"
  "docker.io/bitnami/redis-exporter:latest@sha256:70cad8db3567ac1a1ce877394817a77b0e63ee7b2145bcf6ee9474afbf74f7fd"
)

destination_repositories=(
  "${HARBOR_HOST}/mirror/gitea/gitea"
  "${HARBOR_HOST}/mirror/gitea/runner"
  "${HARBOR_HOST}/mirror/gitea/runner-images"
  "${HARBOR_HOST}/mirror/library/docker"
  "${HARBOR_HOST}/mirror/library/busybox"
  "${HARBOR_HOST}/mirror/bitnami/kubectl"
  "${HARBOR_HOST}/mirror/bitnami/valkey"
  "${HARBOR_HOST}/mirror/bitnami/valkey-sentinel"
  "${HARBOR_HOST}/mirror/bitnami/redis-exporter"
)

echo "Mirroring pinned Gitea prerequisites"
for image_index in "${!source_images[@]}"; do
  source_without_digest=${source_images[$image_index]%%@*}
  source_tag=${source_without_digest##*:}
  mirror_image "${source_images[$image_index]}" "${destination_repositories[$image_index]}:${source_tag}"
done

echo
echo "Seeded charts:"
echo "  ${HARBOR_CHARTS_REPO}/gitea:${GITEA_CHART_VERSION}"
echo "  ${HARBOR_CHARTS_REPO}/actions:${ACTIONS_CHART_VERSION}"
echo "Seeded ${#source_images[@]} pinned linux/amd64 image manifests."
