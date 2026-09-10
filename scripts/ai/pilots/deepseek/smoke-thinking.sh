#!/usr/bin/env bash
# Read-only inference matrix. VLLM_API_KEY is used only in an HTTP header and never printed.
set -Eeuo pipefail
readonly BASE_URL="${BASE_URL:-http://192.168.1.19:8000}"
budgets=false
case "${1:-}" in --budgets) budgets=true ;; '') ;; *) echo "usage: $0 [--budgets]" >&2; exit 2 ;; esac
command -v curl >/dev/null || { echo 'curl is required' >&2; exit 1; }
command -v python3 >/dev/null || { echo 'python3 is required' >&2; exit 1; }
auth=(); [[ -n "${VLLM_API_KEY:-}" ]] && auth=(-H "Authorization: Bearer ${VLLM_API_KEY}")

run_case() {
  local label="$1" thinking="$2" effort="$3" budget="${4:-}" payload response
  payload="$(LABEL="$label" THINKING="$thinking" EFFORT="$effort" BUDGET="$budget" python3 - <<'PY'
import json, os
kw = {"thinking": os.environ["THINKING"] == "true"}
if kw["thinking"]:
    kw["reasoning_effort"] = os.environ["EFFORT"]
body = {"model":"deepseek-v4-flash-vision-exp", "messages":[{"role":"user","content":"Give exactly three concise reasons to test rollback before an inference cutover."}], "temperature":0, "max_tokens":4096, "chat_template_kwargs":kw}
if os.environ["BUDGET"]:
    body["thinking_token_budget"] = int(os.environ["BUDGET"])
print(json.dumps(body, separators=(",",":")))
PY
)"
  response="$(mktemp /tmp/deepseek-thinking.XXXXXX.json)"
  start="$(date +%s)"
  curl -fsS "$BASE_URL/v1/chat/completions" -H 'Content-Type: application/json' "${auth[@]}" --data-binary "$payload" >"$response"
  elapsed="$(( $(date +%s) - start ))"
  LABEL="$label" ELAPSED="$elapsed" python3 - "$response" <<'PY'
import json, os, pathlib, sys
d=json.loads(pathlib.Path(sys.argv[1]).read_text()); c=d["choices"][0]; m=c["message"]
print(json.dumps({"case":os.environ["LABEL"],"elapsed_seconds":int(os.environ["ELAPSED"]),"finish_reason":c.get("finish_reason"),"completion_tokens":d.get("usage",{}).get("completion_tokens"),"has_content":bool(m.get("content")),"has_reasoning":bool(m.get("reasoning_content"))},separators=(",",":")))
PY
  rm -f -- "$response"
}

run_case off false low
run_case low true low
run_case high true high
if "$budgets"; then
  run_case budget512 true high 512
  run_case budget2048 true high 2048
fi
