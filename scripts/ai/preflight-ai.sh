#!/usr/bin/env bash
# Read-only host and manifest preflight. It never changes networking, limits,
# Kubernetes resources, images, or model files.
set -Eeuo pipefail

readonly MODEL_ROOT='/var/lib/ai/models'
readonly GLM_REVISION='25a44fdbf16862a46b7cc9921142c6c81350af2f'
readonly DRAFT_REVISION='dc77ff1c99eeb2df044ee3d4f0094eb033fee410'
readonly EMBEDDING_REVISION='97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
readonly RERANKER_REVISION='e61197ed45024b0ed8a2d74b80b4d909f1255473'

usage() {
  cat <<'USAGE'
Usage: preflight-ai.sh [--fabric-interface IFACE]... [--manifest-dir DIR]

Run independently on spark-1 (192.168.1.19) and spark-2 (192.168.1.20).
Fabric peers default to 192.168.100.10/.11 and 192.168.101.10/.11 according
to the local Spark hostname. All operations are read-only.
USAGE
}
die() { printf 'error: %s\n' "$*" >&2; exit 2; }
failures=0
check() {
  local description="$1"; shift
  if "$@"; then printf 'PASS %s\n' "$description"; else printf 'FAIL %s\n' "$description" >&2; failures=$((failures + 1)); fi
}

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd -- "$script_dir/../.." && pwd)"
declare -a fabric_interfaces=()
manifest_dir="$repository_root/cluster/apps/ai/vllm"
while (($#)); do
  case "$1" in
    --fabric-interface) (($# >= 2)) || die '--fabric-interface requires a value'; fabric_interfaces+=("$2"); shift ;;
    --manifest-dir) (($# >= 2)) || die '--manifest-dir requires a value'; manifest_dir="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

host="$(hostname -s)"
case "$host" in
  spark-1)
    expected_management='192.168.1.19'
    local_fabric_ips=(192.168.100.10 192.168.101.10)
    peer_fabric_ips=(192.168.100.11 192.168.101.11)
    ;;
  spark-2)
    expected_management='192.168.1.20'
    local_fabric_ips=(192.168.100.11 192.168.101.11)
    peer_fabric_ips=(192.168.100.10 192.168.101.10)
    ;;
  *) die "expected hostname spark-1 or spark-2, found $host" ;;
esac

command -v ip >/dev/null || die 'iproute2 is required'

check 'ARM64 host architecture' bash -c 'case "$(uname -m)" in aarch64|arm64) exit 0;; *) exit 1;; esac'
check "management address $expected_management" bash -c "ip -4 -o addr show | awk '{print \$4}' | cut -d/ -f1 | grep -Fxq '$expected_management'"
check 'NVIDIA GPU visible' bash -c 'command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1'
check 'GB10/SM121 compute capability' bash -c "nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | grep -q '12\\.1'"

if ((${#fabric_interfaces[@]} == 0)); then
  # The private links are addressed from these two documented /24s. Discovering
  # by address avoids baking a kernel-dependent ConnectX interface name in here.
  mapfile -t fabric_interfaces < <(ip -4 -o addr show | awk '$4 ~ /^192\\.168\\.(100|101)\\./ {print $2}')
fi
if ((${#fabric_interfaces[@]} == 0)); then
  printf '%s\n' 'FAIL no fabric interface owns a 192.168.100.x or 192.168.101.x address' >&2
  failures=$((failures + 1))
else
  for iface in "${fabric_interfaces[@]}"; do
    check "fabric interface exists: $iface" test -e "/sys/class/net/$iface"
    check "fabric MTU is jumbo (>= 9000): $iface" bash -c "test \"\$(cat '/sys/class/net/$iface/mtu')\" -ge 9000"
  done
fi

if command -v rdma >/dev/null; then
  printf '%s\n' 'INFO RDMA links:'
  rdma link show || { printf '%s\n' 'FAIL unable to inspect RDMA links' >&2; failures=$((failures + 1)); }
else
  printf '%s\n' 'FAIL rdma utility is unavailable' >&2
  failures=$((failures + 1))
fi
if [[ -d /sys/class/infiniband ]] && compgen -G '/sys/class/infiniband/*' >/dev/null; then
  printf 'PASS RDMA HCA(s): %s\n' "$(basename -a /sys/class/infiniband/* | tr '\n' ' ')"
else
  printf '%s\n' 'FAIL no RDMA HCA is exposed under /sys/class/infiniband' >&2
  failures=$((failures + 1))
fi

for index in "${!peer_fabric_ips[@]}"; do
  peer="${peer_fabric_ips[$index]}"
  local_ip="${local_fabric_ips[$index]}"
  check "fabric lane route uses $local_ip -> $peer" bash -c "ip route get '$peer' | grep -Fq 'src $local_ip'"
  check "fabric peer reachable: $peer" ping -n -c 1 -W 2 "$peer"
done

memlock="$(ulimit -l)"
if [[ "$memlock" == unlimited ]] || [[ "$memlock" =~ ^[0-9]+$ && "$memlock" -ge 1048576 ]]; then
  printf 'PASS memlock is sufficient: %s\n' "$memlock"
else
  printf 'FAIL memlock is too low: %s (need unlimited or >= 1048576 KiB)\n' "$memlock" >&2
  failures=$((failures + 1))
fi

if [[ -d "$MODEL_ROOT" ]]; then
  free_gib="$(( $(df -PB1 "$MODEL_ROOT" | awk 'NR==2 {print $4}') / 1024 / 1024 / 1024 ))"
  if (( free_gib >= 190 )); then printf 'PASS model disk free space: %s GiB\n' "$free_gib"; else printf 'FAIL model disk free space: %s GiB (need >= 190 GiB for the ~164 GiB GLM checkpoint plus conservative staging headroom)\n' "$free_gib" >&2; failures=$((failures + 1)); fi
  for model_revision in \
    "GLM-5.3-Flash-EXL3:$GLM_REVISION" \
    "GLM-5.3-Flash-DFlash2:$DRAFT_REVISION" \
    "Qwen3-Embedding-0.6B:$EMBEDDING_REVISION" \
    "Qwen3-Reranker-0.6B:$RERANKER_REVISION"; do
    model_name="${model_revision%%:*}"; revision="${model_revision#*:}"
    check "ready marker for $model_name" bash -c "test \"\$(cat '$MODEL_ROOT/$model_name/.ready' 2>/dev/null)\" = '$revision'"
  done
else
  printf 'FAIL model root is absent: %s\n' "$MODEL_ROOT" >&2
  failures=$((failures + 1))
fi

if [[ -n "$manifest_dir" ]]; then
  [[ -d "$manifest_dir" ]] || die "manifest directory does not exist: $manifest_dir"
  if command -v kustomize >/dev/null; then
    check "kustomize manifest render: $manifest_dir" kustomize build "$manifest_dir"
  elif command -v kubectl >/dev/null; then
    check "kubectl kustomize manifest render: $manifest_dir" kubectl kustomize "$manifest_dir"
  else
    die 'kustomize or kubectl is required to render --manifest-dir'
  fi
fi

if ((failures)); then
  printf 'PREFLIGHT_FAILED failures=%d\n' "$failures" >&2
  exit 1
fi
printf '%s\n' 'PREFLIGHT_OK'
