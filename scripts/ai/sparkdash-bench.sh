#!/usr/bin/env bash
# Bounded, operator-invoked OpenAI-compatible benchmark runner.
#
# It deliberately does not start sparkDash, call kubectl, create an SSH tunnel,
# or accept an endpoint/key on its command line.  The operator owns the
# loopback-only port forward; benchmark traffic is restricted to that forward.
set -euo pipefail

readonly SPARKDASH_REPOSITORY='https://github.com/MiaAI-Lab/sparkDash.git'
readonly SPARKDASH_COMMIT='b950136dbdf26f0bf3f930379ca0e18ceb5c6e9e'
readonly CACHE_ROOT="${XDG_CACHE_HOME:-/tmp}/sparkdash-audit"
readonly SOURCE_DIR="${SPARKDASH_AUDIT_CACHE:-${CACHE_ROOT}/${SPARKDASH_COMMIT}}"

usage() {
  cat <<'EOF'
Usage:
  sparkdash-bench.sh fetch-source
  sparkdash-bench.sh run baseline --execute
  sparkdash-bench.sh run extended --execute

Environment required by `run` (never put the key on a command line):
  VLLM_API_KEY       bearer token for the locally forwarded vLLM endpoint

Environment optional:
  VLLM_BASE_URL      http://127.0.0.1:8000 (default; loopback only)
  VLLM_MODEL         model id; defaults to the first /v1/models id
  SPARKDASH_BENCH_OUT_DIR  output directory (default: ./artifacts/ai-bench)
  SPARKDASH_AUDIT_CACHE    audited-source cache directory

`baseline` is capped at 8k prompt context. `extended` adds 64k context.
Both runs are intentionally inert unless the exact `--execute` confirmation is
present. This script never creates SSH tunnels or deploys anything.
EOF
}

fetch_source() {
  command -v git >/dev/null || { echo 'git is required to fetch audited source' >&2; exit 1; }
  if [[ -d "$SOURCE_DIR/.git" ]]; then
    [[ "$(git -C "$SOURCE_DIR" rev-parse HEAD 2>/dev/null || true)" == "$SPARKDASH_COMMIT" ]] || {
      echo "Refusing to replace non-pinned audited-source cache: $SOURCE_DIR" >&2
      exit 1
    }
    printf 'Audited sparkDash source already present: %s\nCommit: %s\n' "$SOURCE_DIR" "$SPARKDASH_COMMIT"
    return
  fi
  [[ ! -e "$SOURCE_DIR" ]] || {
    echo "Refusing to use non-repository audited-source path: $SOURCE_DIR" >&2
    exit 1
  }
  mkdir -p "$SOURCE_DIR"
  git -C "$SOURCE_DIR" init -q
  git -C "$SOURCE_DIR" remote add origin "$SPARKDASH_REPOSITORY"
  # Request the reviewed object by immutable id, never a moving branch tip.
  # A host credential helper must not pause this explicit fetch interactively.
  GIT_TERMINAL_PROMPT=0 git -C "$SOURCE_DIR" fetch -q --depth=1 origin "$SPARKDASH_COMMIT"
  git -C "$SOURCE_DIR" checkout -q --detach FETCH_HEAD
  [[ "$(git -C "$SOURCE_DIR" rev-parse HEAD)" == "$SPARKDASH_COMMIT" ]] || {
    echo 'audited-source commit verification failed' >&2
    exit 1
  }
  printf 'Audited sparkDash source: %s\nCommit: %s\n' "$SOURCE_DIR" "$SPARKDASH_COMMIT"
}

require_source() {
  [[ -d "$SOURCE_DIR/.git" ]] || {
    echo 'No audited source cache. Run: sparkdash-bench.sh fetch-source' >&2
    exit 1
  }
  [[ "$(git -C "$SOURCE_DIR" rev-parse HEAD 2>/dev/null || true)" == "$SPARKDASH_COMMIT" ]] || {
    echo 'Audited source is absent or not the pinned commit. Re-run fetch-source.' >&2
    exit 1
  }
}

run_benchmark() {
  local phase="$1"
  local confirmation="${2:-}"
  [[ "$confirmation" == '--execute' && -z "${3:-}" ]] || {
    echo 'Benchmark not started: use `run baseline --execute` or `run extended --execute`.' >&2
    exit 2
  }
  [[ "$phase" == 'baseline' || "$phase" == 'extended' ]] || {
    echo 'phase must be baseline or extended' >&2
    exit 2
  }
  require_source
  [[ -n "${VLLM_API_KEY:-}" ]] || { echo 'VLLM_API_KEY must be set in the environment' >&2; exit 2; }

  local out_dir="${SPARKDASH_BENCH_OUT_DIR:-$PWD/artifacts/ai-bench}"
  mkdir -p "$out_dir"
  # The key exists only in this process environment and the Node child env.
  # Do not use `set -x`, which could reveal it in a shell trace.
  node - "$phase" "$out_dir" "$SPARKDASH_COMMIT" <<'NODE'
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const [phase, outputDir, auditedCommit] = process.argv.slice(2);
const suppliedBase = process.env.VLLM_BASE_URL || 'http://127.0.0.1:8000';
let target;
try { target = new URL(suppliedBase); } catch { fail('VLLM_BASE_URL is not a URL'); }
if (target.protocol !== 'http:' || !['127.0.0.1', 'localhost', '::1', '[::1]'].includes(target.hostname) ||
    (target.pathname !== '/' && target.pathname !== '') || target.username || target.password || target.search || target.hash) {
  fail('VLLM_BASE_URL must be a loopback HTTP origin with no path');
}
target.pathname = target.pathname.replace(/\/$/, '');
const baseUrl = target.toString().replace(/\/$/, '');
const apiKey = process.env.VLLM_API_KEY;
if (!apiKey) fail('VLLM_API_KEY is required');

const REQUEST_TIMEOUT_MS = 300_000;
const MAX_DECODE_TOKENS = 400;
const prefillTargets = phase === 'baseline' ? [1024, 8192] : [65536];
const decodeCases = phase === 'baseline'
  ? [['prose', 1], ['code', 1], ['prose', 4], ['code', 4]]
  : [];

function fail(message) { console.error(`sparkdash-bench: ${message}`); process.exit(2); }
function nowIso() { return new Date().toISOString(); }
function prefillPrompt(targetTokens, label) {
  // Approximation is deliberate: use the server's returned usage.prompt_tokens
  // as the measurement denominator. A unique salt prevents prefix-cache reuse.
  const salt = crypto.randomUUID();
  const header = `[sparkdash-prefill ${label} ${salt}]\nIgnore filler. Reply only OK.\n`;
  const footer = '\nReply only OK.';
  return header + ' the'.repeat(Math.max(1, targetTokens - Math.ceil((header.length + footer.length) / 4))) + footer;
}
function decodePrompt(kind, index) {
  const nonce = crypto.randomUUID();
  if (kind === 'code') return `Write Python functions clamp_00 through clamp_49. Output code only. Continue until the output limit. Stream ${index}; nonce ${nonce}.`;
  return `Explain how a hash map resolves collisions, with concrete examples. Continue until the output limit. Stream ${index}; nonce ${nonce}.`;
}
async function modelId() {
  let response;
  try {
    response = await localFetch('/v1/models', { method: 'GET' }, AbortSignal.timeout(REQUEST_TIMEOUT_MS));
  } catch { fail('could not read /v1/models'); }
  if (!response.ok) fail(`/v1/models returned HTTP ${response.status}`);
  const data = await response.json();
  const id = process.env.VLLM_MODEL || data?.data?.[0]?.id;
  if (!id || typeof id !== 'string') fail('Set VLLM_MODEL: /v1/models did not provide a model id');
  return id;
}
async function localFetch(endpoint, options, signal) {
  return fetch(`${baseUrl}${endpoint}`, {
    ...options,
    // Never follow a local forward to another endpoint, even another loopback URL.
    redirect: 'error',
    signal,
    headers: { Authorization: `Bearer ${apiKey}`, ...(options.headers || {}) },
  });
}
async function streamRequest(body) {
  // Compare visible prose/code, not the server's default high-effort thinking.
  body.chat_template_kwargs = { enable_thinking: false };
  const started = performance.now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  let response;
  try {
    response = await localFetch('/v1/chat/completions', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
    }, controller.signal);
  } catch (error) {
    clearTimeout(timer);
    return { error: error?.name === 'AbortError' ? 'request timed out' : 'request failed' };
  }
  if (!response.ok || !response.body) {
    clearTimeout(timer);
    return { error: `HTTP ${response.status}` };
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffered = '', firstTokenAt = null, lastTokenAt = null, usage = null;
  try {
    for (;;) {
      const part = await reader.read();
      if (part.done) break;
      buffered += decoder.decode(part.value, { stream: true });
      const lines = buffered.split('\n'); buffered = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (!raw || raw === '[DONE]') continue;
        let event; try { event = JSON.parse(raw); } catch { continue; }
        if (event.usage) usage = event.usage;
        const delta = event.choices?.[0]?.delta || {};
        if (delta.content || delta.reasoning_content) {
          const at = performance.now();
          if (firstTokenAt === null) firstTokenAt = at;
          lastTokenAt = at;
        }
      }
    }
  } catch (error) {
    return { error: error?.name === 'AbortError' ? 'request timed out' : 'stream read failed' };
  } finally { clearTimeout(timer); }
  const ended = performance.now();
  const promptTokens = Number(usage?.prompt_tokens || 0);
  const completionTokens = Number(usage?.completion_tokens || 0);
  const ttftMs = firstTokenAt === null ? null : Math.round(firstTokenAt - started);
  const decodeMs = firstTokenAt === null || lastTokenAt === null ? null : lastTokenAt - firstTokenAt;
  return {
    prompt_tokens: promptTokens || null,
    completion_tokens: completionTokens || null,
    ttft_first_token_ms: ttftMs,
    decode_tokens_per_s: decodeMs && completionTokens > 1 ? Number(((completionTokens - 1) / (decodeMs / 1000)).toFixed(2)) : null,
    elapsed_ms: Math.round(ended - started),
    error: firstTokenAt === null ? 'no streamed token' : null,
  };
}
async function prefillCase(model, targetTokens, pass, prompt) {
  const r = await streamRequest({ model, messages: [{ role: 'user', content: prompt }], max_tokens: 8, temperature: 0, top_p: 1, stream: true, stream_options: { include_usage: true } });
  return { kind: 'prefill', pass, target_tokens_approx: targetTokens, ...r,
    prefill_tokens_per_s: r.prompt_tokens && r.ttft_first_token_ms ? Number((r.prompt_tokens / (r.ttft_first_token_ms / 1000)).toFixed(2)) : null };
}
async function decodeCase(model, kind, concurrency) {
  const streams = await Promise.all(Array.from({ length: concurrency }, (_, i) => streamRequest({
    model, messages: [{ role: 'user', content: decodePrompt(kind, i + 1) }], max_tokens: MAX_DECODE_TOKENS,
    temperature: 0, top_p: 1, stream: true, stream_options: { include_usage: true },
  })));
  const ok = streams.filter((r) => !r.error && r.decode_tokens_per_s !== null);
  return { kind: 'decode', prompt_kind: kind, concurrency, max_tokens: MAX_DECODE_TOKENS,
    streams, mean_decode_tokens_per_s: ok.length ? Number((ok.reduce((n, r) => n + r.decode_tokens_per_s, 0) / ok.length).toFixed(2)) : null,
    aggregate_decode_tokens_per_s: ok.length ? Number(ok.reduce((n, r) => n + r.decode_tokens_per_s, 0).toFixed(2)) : null };
}
(async () => {
  const runStartedAt = nowIso();
  const model = await modelId();
  const results = [];
  for (const size of prefillTargets) {
    // "first-observed" does not restart vLLM. The exact repeat deliberately
    // permits a prefix-cache hit, so it is a cache-warm comparison.
    const prompt = prefillPrompt(size, 'warm-pair');
    results.push(await prefillCase(model, size, 'first-observed', prompt));
    results.push(await prefillCase(model, size, 'warm-repeat-prefix-cache', prompt));
  }
  for (const [kind, concurrency] of decodeCases) results.push(await decodeCase(model, kind, concurrency));
  const report = { schema: 1, started_at: runStartedAt, completed_at: nowIso(), phase, audited_sparkdash_commit: auditedCommit,
    target: 'loopback-only (redacted)', model, thinking: false, limits: { max_context_target_tokens: Math.max(...prefillTargets), max_decode_tokens: MAX_DECODE_TOKENS, request_timeout_ms: REQUEST_TIMEOUT_MS }, results };
  const destination = path.join(outputDir, `sparkdash-${phase}-${nowIso().replace(/[:.]/g, '-')}.json`);
  fs.writeFileSync(destination, JSON.stringify(report, null, 2) + '\n', { mode: 0o600 });
  fs.chmodSync(destination, 0o600);
  console.log(destination);
  if (results.some(r => r.error || r.streams?.some(s => s.error))) process.exitCode = 1;
})().catch(() => fail('benchmark failed'));
NODE
}

case "${1:-}" in
  fetch-source) [[ $# -eq 1 ]] || { usage >&2; exit 2; }; fetch_source ;;
  run) run_benchmark "${2:-}" "${3:-}" "${4:-}" ;;
  -h|--help|help|'') usage ;;
  *) usage >&2; exit 2 ;;
esac
