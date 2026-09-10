#!/usr/bin/env bash
set -Eeuo pipefail
[[ -n "${VLLM_API_KEY:-}" ]] || { echo 'VLLM_API_KEY is required; refusing an unauthenticated LAN listener' >&2; exit 1; }
readonly expected_revision='86f746b36186f0e567729a5c06a8c918caba82a9'
[[ "$(</model/.ready)" == "$expected_revision" && -f /model/config.json && -f /model/encoding/encoding_dsv4.py ]] || { echo 'pinned model is not ready' >&2; exit 1; }

# Source-exact defaults from recipe f3d76450. A container recreation restores
# the immutable base, so all runtime mutations are reversible and fail closed.
cp /model/encoding/encoding_dsv4.py /usr/local/lib/python3.12/dist-packages/vllm/tokenizers/deepseek_v4_encoding.py
python3 - <<'PY'
from pathlib import Path
p = Path('/usr/local/lib/python3.12/dist-packages/vllm/tokenizers/deepseek_v4.py')
s = p.read_text()
old = '''elif reasoning_effort in ("max", "xhigh"):
                reasoning_effort = "max"
            else:
                reasoning_effort = "high"'''
new = '''elif reasoning_effort in ("max", "xhigh"):
                reasoning_effort = "max"
            elif reasoning_effort == "high":
                reasoning_effort = "high"
            else:
                reasoning_effort = "low"'''
if new not in s:
    if old not in s:
        raise SystemExit('reasoning-effort source lock did not match')
    p.write_text(s.replace(old, new))
PY
python3 /opt/dspark-patches/hotfix-encoding-dsv4-issue21.py
case "${DSPARK_ENABLE_THINKING_BUDGET:-0}" in
  0) ;;
  1) python3 /opt/dspark-patches/hotfix-dsv4-issue31-v2-thinking-budget-gpu.py ;;
  *) echo 'DSPARK_ENABLE_THINKING_BUDGET must be 0 or 1' >&2; exit 2 ;;
esac
python3 /opt/dspark-patches/hotfix-dsv4-issue55-tool-truncation.py
bash /opt/dspark-patches/hotfix-nvfp4-ds-mla-issue22.sh
bash /opt/dspark-patches/hotfix-gb10-spin-wait.sh
python3 /opt/dspark-patches/hotfix-vllm-issue117-shm-ring-buffer.py
for patch in hotfix-dsv4-mtp-buffer-50312.sh hotfix-dsv4-skip-topk-49486.sh hotfix-dsv4-dense-prefill-indexer-48407.sh hotfix-dsv4-skip-empty-c128-48957.sh hotfix-dsv4-flashmla-workspace-50298.sh hotfix-dsv4-grammar-advance.sh; do bash "/opt/dspark-patches/$patch"; done
python3 /opt/dspark-patches/hotfix-dsv4-vision-exp.py
case "${DSPARK_ENABLE_SP_INDEXER:-0}" in 0) ;; 1) python3 /opt/dspark-patches/hotfix-dsv4-sp-indexer-prefill.py ;; *) echo 'DSPARK_ENABLE_SP_INDEXER must be 0 or 1' >&2; exit 2 ;; esac
case "${DSPARK_ENABLE_DEEPGEMM_SM121_ALIAS:-0}" in 0) ;; 1) bash /opt/dspark-patches/hotfix-deepgemm-sm121-mqa-header-alias.sh ;; *) echo 'DSPARK_ENABLE_DEEPGEMM_SM121_ALIAS must be 0 or 1' >&2; exit 2 ;; esac
python3 /opt/dspark-patches/hotfix-vllm-empty-encoder-output.py
python3 /opt/dspark-patches/hotfix-dsv4-issue27-partial-prefill-concurrency.py
python3 /opt/dspark-patches/hotfix-dsv4-issue43-decode-fairness-and-diag.py
python3 /opt/dspark-patches/hotfix-dsv4-issue26-hybrid-swa-min.py
python3 /opt/dspark-patches/hotfix-dsv4-issue133-triton-specialization.py
python3 /opt/dspark-patches/hotfix-dsv4-runtime-ablation.py
python3 /opt/dspark-patches/hotfix-dsv4-suppress-stops-in-reasoning.py
if [[ -n "${VLLM_API_KEY:-}" ]]; then
  bash /opt/dspark-patches/hotfix-vllm-redact-api-key-log.sh
  bash /opt/dspark-patches/hotfix-vllm-redact-api-key-log.sh --status
fi
export NCCL_IB_GID_INDEX="$(python3 /opt/dspark-pilot/resolve-gid.py "$NCCL_IB_HCA" "$VLLM_HOST_IP" "$FABRIC_SECONDARY_HCA" "$FABRIC_SECONDARY_IP")"
export NCCL_IB_HCA="=$NCCL_IB_HCA,$FABRIC_SECONDARY_HCA"
ulimit -l unlimited

case "${DEFAULT_THINKING:-low}" in
  off) thinking='{"thinking":false}' ;; low|high|max) thinking="{\"thinking\":true,\"reasoning_effort\":\"${DEFAULT_THINKING:-low}\"}" ;; *) echo 'DEFAULT_THINKING must be off, low, high, or max' >&2; exit 2 ;; esac
spec='{"method":"dspark","num_speculative_tokens":6,"draft_sample_method":"probabilistic"}'
args=(vllm serve /model --served-model-name deepseek-v4-flash-vision-exp --host "${API_BIND_IP}" --port 8000 --trust-remote-code --tensor-parallel-size 2 --pipeline-parallel-size 1 --kv-cache-dtype nvfp4_ds_mla --block-size 256 --max-model-len 262144 --max-num-seqs 4 --max-num-batched-tokens 8192 --long-prefill-token-threshold 1024 --max-cudagraph-capture-size 32 --gpu-memory-utilization 0.78 --enable-prefix-caching --enable-prompt-tokens-details --async-scheduling --enable-chunked-prefill --speculative-config "$spec" --tokenizer-mode deepseek_v4 --limit-mm-per-prompt '{"image":4}' --distributed-executor-backend mp --moe-backend flashinfer_b12x --tool-call-parser deepseek_v4 --enable-auto-tool-choice --reasoning-parser deepseek_v4 --reasoning-config '{"reasoning_parser":"deepseek_v4","reasoning_start_str":"<think>","reasoning_end_str":"</think>"}' --default-chat-template-kwargs "$thinking" --generation-config vllm --enable-flashinfer-autotune --nnodes 2 --node-rank "$NODE_RANK" --master-addr 192.168.100.10 --master-port 25054)
[[ "$NODE_RANK" == 1 ]] && args+=(--headless)
exec "${args[@]}"
