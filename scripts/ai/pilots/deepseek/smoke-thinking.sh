#!/usr/bin/env bash
# Bounded loopback-only smoke; credentials stay in the Node process environment.
set -Eeuo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
profiles=off,low,high
case "${1:-}" in
  --budgets) profiles+=,budget-512,budget-2048 ;;
  '') ;;
  *) echo "Usage: $0 [--budgets]" >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || { echo 'Too many arguments' >&2; exit 2; }
[[ -n "${VLLM_API_KEY:-}" ]] || { echo 'VLLM_API_KEY required in environment' >&2; exit 2; }
output="$(mktemp -d /tmp/deepseek-thinking.XXXXXX)"
export VLLM_MODEL=deepseek-v4-flash-vision-exp
exec node "$script_dir/../../bench/run.mjs" --recipe deepseek-smoke \
  --family deepseek --profiles "$profiles" --cases json-schedule \
  --concurrency 1 --output "$output" --execute
