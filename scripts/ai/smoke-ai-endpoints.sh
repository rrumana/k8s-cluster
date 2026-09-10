#!/usr/bin/env bash
# Read-only HTTP smoke checks for endpoints exposed by local kubectl port-forwards.
set -Eeuo pipefail

usage() {
  cat <<'USAGE'
Usage: smoke-ai-endpoints.sh --base-url http://127.0.0.1:PORT [--base-url ...]
       smoke-ai-endpoints.sh --exercise --glm-base URL [--embedding-base URL --reranker-base URL]

Standard mode checks only GET /health and GET /v1/models. It does not run an
inference, benchmark, write, or cluster mutation. --exercise additionally
makes a deterministic GLM request. Supply both RAG URLs to also exercise
embedding and reranking; supplying only one RAG URL is rejected. VLLM_API_KEY
is read only from the environment.
USAGE
}
die() { printf 'error: %s\n' "$*" >&2; exit 2; }

declare -a base_urls=()
exercise=false
glm_base=''
embedding_base=''
reranker_base=''
while (($#)); do
  case "$1" in
    --base-url) (($# >= 2)) || die '--base-url requires a value'; base_urls+=("${2%/}"); shift ;;
    --exercise) exercise=true ;;
    --glm-base) (($# >= 2)) || die '--glm-base requires a value'; glm_base="${2%/}"; shift ;;
    --embedding-base) (($# >= 2)) || die '--embedding-base requires a value'; embedding_base="${2%/}"; shift ;;
    --reranker-base) (($# >= 2)) || die '--reranker-base requires a value'; reranker_base="${2%/}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done
command -v python3 >/dev/null || die 'python3 is required'
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if "$exercise"; then
  [[ -n "$glm_base" ]] || die '--exercise requires --glm-base'
  if [[ -n "$embedding_base" || -n "$reranker_base" ]]; then
    [[ -n "$embedding_base" && -n "$reranker_base" ]] || die '--embedding-base and --reranker-base must be supplied together'
  fi
  exercise_command=(python3 "$script_dir/smoke-ai-inference.py" --glm-base "$glm_base")
  if [[ -n "$embedding_base" ]]; then
    exercise_command+=(--embedding-base "$embedding_base" --reranker-base "$reranker_base")
  fi
  exec "${exercise_command[@]}"
fi

((${#base_urls[@]})) || die 'at least one --base-url is required'
smoke_command=(python3 "$script_dir/smoke-ai-inference.py")
for base_url in "${base_urls[@]}"; do smoke_command+=(--check-base "$base_url"); done
exec "${smoke_command[@]}"
