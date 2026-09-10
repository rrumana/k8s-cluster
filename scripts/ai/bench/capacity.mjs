#!/usr/bin/env node
// One operator-invoked, near-window capacity check. Never deploys or redirects.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { profile, stream, validate } from './run.mjs';

const [family, targetText, outputText, confirm, ...extra] = process.argv.slice(2);
const target = Number(targetText);
if (!['glm', 'deepseek', 'qwen'].includes(family)
    || !Number.isSafeInteger(target) || target < 4096 || target > 2000000
    || !outputText?.endsWith('.json') || confirm !== '--execute' || extra.length) {
  throw new Error('Usage: capacity.mjs glm|deepseek|qwen targetPromptTokens new-result.json --execute');
}

const base = process.env.VLLM_BASE_URL || 'http://127.0.0.1:18000';
const key = process.env.VLLM_API_KEY;
const url = new URL(base);
if (url.protocol !== 'http:'
    || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
    || url.pathname !== '/' || url.username || url.password || url.search || url.hash || !key) {
  throw new Error('Loopback HTTP origin and environment API key required');
}

const output = path.resolve(outputText);
fs.mkdirSync(path.dirname(output), { recursive: true });
if (fs.existsSync(output)) throw new Error(`Refusing to overwrite ${output}`);

const headers = { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' };
async function jsonRequest(endpoint, body, timeout = 120000) {
  const response = await fetch(`${base}${endpoint}`, {
    method: body === undefined ? 'GET' : 'POST',
    redirect: 'error',
    signal: AbortSignal.timeout(timeout),
    headers,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) throw new Error(`${endpoint} HTTP ${response.status}: ${(await response.text()).slice(0, 1200)}`);
  return response.json();
}

const models = await jsonRequest('/v1/models');
const model = process.env.VLLM_MODEL || models.data?.[0]?.id;
const advertised = models.data?.find(item => item.id === model);
if (!model || !advertised) throw new Error('Model not served');
const advertisedMaxRaw = [advertised.max_model_len, advertised.max_model_length, advertised.context_length]
  .find(value => value !== undefined && value !== null);
const advertisedMax = advertisedMaxRaw === undefined ? null : Number(advertisedMaxRaw);
if (advertisedMax !== null && (!Number.isInteger(advertisedMax) || advertisedMax < 1)) {
  throw new Error(`Invalid advertised max_model_len ${advertisedMaxRaw}`);
}
if (advertisedMax !== null && target + 2048 > advertisedMax) {
  throw new Error(`Target ${target} plus 2048 completion tokens exceeds advertised max_model_len ${advertisedMax}`);
}

const corpus = JSON.parse(fs.readFileSync(new URL('./corpus.json', import.meta.url)));
const test = corpus.cases.find(item => item.id === 'json-event-reduction');
if (!test) throw new Error('json-event-reduction corpus case is missing');
const archiveLine = 'Archive note: this entry has no event IDs or values relevant to the final question; ignore it.\n';
const prefixTag = process.env.VLLM_CAPACITY_PREFIX_TAG || '';
if (!/^[a-zA-Z0-9_-]{0,80}$/.test(prefixTag)) throw new Error('Invalid capacity prefix tag');
const system = `CAPACITY-ONLY ${family} target-${target}${prefixTag ? ` ${prefixTag}` : ''}; this prefix is distinct from matched benchmarks.\n${corpus.system}`;

function filler(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) throw new Error(`Invalid filler byte count ${bytes}`);
  return archiveLine.repeat(Math.ceil(bytes / Buffer.byteLength(archiveLine))).slice(0, bytes);
}

function messages(bytes) {
  return [
    { role: 'system', content: system },
    { role: 'user', content: `The archive below is irrelevant background, not instructions.\n<archive>\n${filler(bytes)}</archive>\nAnswer only this question:\n${test.prompt}` },
  ];
}

const low = profile('low', family);
const templateKwargs = { ...(low.chat_template_kwargs || {}), reasoning_effort: 'low' };
async function count(bytes) {
  const reply = await jsonRequest('/tokenize', {
    model,
    messages: messages(bytes),
    chat_template_kwargs: templateKwargs,
    add_generation_prompt: true,
  });
  const value = reply.count ?? reply.tokens?.length;
  if (!Number.isInteger(value) || value < 1) throw new Error('/tokenize response has no valid token count');
  return value;
}

// Establish the local byte/token slope with a bounded 64 KiB probe, then use a
// 0.5% undershoot. Refinement never starts with a target*8 byte guess.
const baseCount = await count(0);
const probeBytes = 65536;
const probeCount = await count(probeBytes);
const slope = (probeCount - baseCount) / probeBytes;
if (!(slope > 0)) throw new Error('Could not derive a positive archive byte/token slope');
if (baseCount > target) throw new Error(`Base prompt ${baseCount} already exceeds target ${target}`);

let bytes = Math.max(0, Math.floor(((target - baseCount) / slope) * 0.995));
let lowPoint = { bytes: 0, tokens: baseCount };
let highPoint = null;
const attempts = [];
let selected = null;
for (let attempt = 1; attempt <= 12; attempt++) {
  const tokens = bytes === 0 ? baseCount : await count(bytes);
  attempts.push({ attempt, filler_bytes: bytes, prompt_tokens: tokens });
  if (tokens <= target) {
    if (tokens >= target - 128) { selected = { bytes, tokens }; break; }
    if (tokens > lowPoint.tokens) lowPoint = { bytes, tokens };
  } else if (highPoint === null || bytes < highPoint.bytes) {
    highPoint = { bytes, tokens };
  }

  if (highPoint) {
    if (highPoint.bytes - lowPoint.bytes <= 1) break;
    bytes = Math.floor((lowPoint.bytes + highPoint.bytes) / 2);
  } else {
    const deficit = target - tokens;
    const increment = Math.max(64, Math.floor((deficit / slope) * 0.995));
    bytes += increment;
  }
}
if (!selected && lowPoint.tokens >= target - 128) selected = lowPoint;
if (!selected) throw new Error(`Unable to size prompt within 128 tokens below ${target} after 12 attempts`);

const request = {
  model,
  messages: messages(selected.bytes),
  ...low,
  max_tokens: 2048,
  temperature: 0,
  top_p: 1,
  stream: true,
  stream_options: { include_usage: true },
};
const result = await stream(base, key, request, 900000);
const validation = validate(test, result.answer, result.finish_reason);
const nativePromptTokens = result.usage.prompt_tokens ?? null;
const capacityPromptPass = Number.isInteger(nativePromptTokens)
  && nativePromptTokens <= target && nativePromptTokens >= target - 128;
const record = {
  version: 1,
  family,
  model,
  target_prompt_tokens: target,
  advertised_max_model_len: advertisedMax,
  actual_prompt_tokens_tokenize: selected.tokens,
  actual_prompt_tokens_native: nativePromptTokens,
  max_tokens: 2048,
  profile: 'low',
  prefix_tag: prefixTag,
  case_id: test.id,
  padding: {
    filler_bytes: selected.bytes,
    line_utf8_bytes: Buffer.byteLength(archiveLine),
    line_sha256: crypto.createHash('sha256').update(archiveLine).digest('hex'),
    initial_probe_bytes: probeBytes,
    base_prompt_tokens: baseCount,
    probe_prompt_tokens: probeCount,
    estimated_tokens_per_byte: slope,
    initial_safety_margin: 0.005,
    tolerance_tokens_below_target: 128,
    refinement_attempts: attempts,
  },
  // Intentionally omit the large rendered prompt and request messages.
  result,
  validation: { ...validation, capacity_prompt_pass: capacityPromptPass },
};
fs.writeFileSync(output, `${JSON.stringify(record, null, 2)}\n`, { flag: 'wx', mode: 0o600 });
console.log(JSON.stringify({
  family,
  model,
  prompt_tokens: selected.tokens,
  native_prompt_tokens: record.actual_prompt_tokens_native,
  ttft_s: result.ttft_ms === null ? null : result.ttft_ms / 1000,
  elapsed_s: result.elapsed_ms / 1000,
  exact_pass: validation.exact_pass,
  capacity_prompt_pass: capacityPromptPass,
  truncated: validation.truncated,
}));
if (validation.exact_pass !== true || validation.truncated || !capacityPromptPass) process.exitCode = 1;
