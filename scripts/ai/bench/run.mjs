#!/usr/bin/env node
// Operator-invoked benchmark; never deploys or follows redirects. Node >= 20.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import http from 'node:http';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';

export function profile(name, family = 'glm') {
  if (name === 'off') return { chat_template_kwargs: { thinking: false, enable_thinking: false } };
  if (['low', 'high', 'max'].includes(name)) return {
    reasoning_effort: family === 'qwen' && name !== 'low' ? 'xhigh' : name,
    chat_template_kwargs: { thinking: true, enable_thinking: true, reasoning_effort: family === 'qwen' && name !== 'low' ? 'xhigh' : name },
  };
  const match = /^budget-(\d+)$/.exec(name);
  if (!match || !Number.isSafeInteger(Number(match[1])) || Number(match[1]) > 32768) throw new Error(`Unknown profile ${name}`);
  return { ...profile('high', family), thinking_token_budget: Number(match[1]) };
}

export function validate(test, answer, finishReason) {
  const result = { truncated: finishReason === 'length', words: answer.trim().split(/\s+/).filter(Boolean).length };
  if (test.kind !== 'json') return { ...result, exact_pass: null, review_required: true };
  try { return { ...result, valid_json: true, exact_pass: !result.truncated && isDeepStrictEqual(JSON.parse(answer), test.expected) }; }
  catch { return { ...result, valid_json: false, exact_pass: false }; }
}

export async function stream(base, key, body, timeoutMs = 600000) {
  const start = performance.now();
  const events = [];
  let usage = null, finish = null, answer = '', reasoning = '', done = false;
  let first = null, last = null, firstAnswer = null, firstReasoning = null, lastReasoning = null, lastAnswer = null;
  // Native HTTP has no hidden fetch/undici 300-second body-idle deadline.
  // Long cold prefills can legitimately emit no SSE data for longer than that.
  // Keep one explicit total deadline and never follow redirects with credentials.
  const url = new URL(`${base}/v1/chat/completions`);
  if (url.protocol !== 'http:') throw new Error('Benchmark streaming requires HTTP');
  const payload = JSON.stringify(body);
  const res = await new Promise((resolve, reject) => {
    const req = http.request(url, {
      method: 'POST', signal: AbortSignal.timeout(timeoutMs),
      headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload) },
    }, resolve);
    req.on('error', reject);
    req.end(payload);
  });
  if (res.statusCode < 200 || res.statusCode >= 300) {
    let message = '';
    for await (const chunk of res) {
      message += chunk.toString('utf8');
      if (message.length >= 1200) break;
    }
    throw new Error(`HTTP ${res.statusCode}: ${message.slice(0, 1200)}`);
  }
  let pending = '';
  const decoder = new TextDecoder();
  function consume(line) {
    if (!line.startsWith('data:')) return;
    const raw = line.slice(5).trim();
    if (!raw) return;
    if (raw === '[DONE]') { done = true; return; }
    const event = JSON.parse(raw);
    if (event.error) throw new Error(`Streaming API error: ${JSON.stringify(event.error)}`);
    const t = performance.now() - start;
    if (event.usage) usage = event.usage;
    const choice = event.choices?.[0];
    if (choice?.finish_reason) finish = choice.finish_reason;
    const delta = choice?.delta || {};
    const r = delta.reasoning ?? delta.reasoning_content ?? '';
    const a = delta.content ?? '';
    if (r || a) { first ??= t; last = t; }
    if (r) { firstReasoning ??= t; lastReasoning = t; reasoning += r; }
    if (a) { firstAnswer ??= t; lastAnswer = t; answer += a; }
    // Preserve chunk timing, not a fabricated one-token-per-SSE assumption.
    events.push({ ms: t, reasoning: r, content: a, token_ids: choice?.token_ids ?? delta.token_ids ?? null });
  }
  for await (const chunk of res) {
    pending += decoder.decode(chunk, { stream: true });
    const lines = pending.split('\n'); pending = lines.pop();
    for (const line of lines) consume(line.trimEnd());
  }
  pending += decoder.decode();
  if (pending.trim()) consume(pending.trimEnd());
  if (!done || !finish || !usage || !Number.isInteger(usage.completion_tokens) || usage.completion_tokens < 0) throw new Error('Incomplete stream: missing DONE, finish_reason, or valid usage');
  const elapsed = performance.now() - start;
  const tokens = usage.completion_tokens;
  return {
    usage, finish_reason: finish, answer, reasoning, events,
    elapsed_ms: elapsed, ttft_ms: first, time_to_first_answer_ms: firstAnswer,
    reasoning_duration_ms: firstReasoning === null ? null : lastReasoning - firstReasoning,
    answer_duration_ms: firstAnswer === null ? null : lastAnswer - firstAnswer,
    // Chunked speculative output makes this a client-side approximation.
    decode_tokens_per_s: first !== null && last > first && tokens > 1 ? (tokens - 1) * 1000 / (last - first) : null,
    end_to_end_tokens_per_s: tokens * 1000 / elapsed,
  };
}

async function tokenize(base, key, model, text) {
  if (!text) return 0;
  const r = await fetch(`${base}/tokenize`, {
    method: 'POST', redirect: 'error', signal: AbortSignal.timeout(30000),
    headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, prompt: text, add_special_tokens: false }),
  });
  if (!r.ok) return null;
  return (await r.json()).count ?? null;
}

async function main() {
  const args = process.argv.slice(2);
  const opt = {};
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--execute') opt.execute = true;
    else if (args[i].startsWith('--') && args[i + 1] && !args[i + 1].startsWith('--')) opt[args[i].slice(2)] = args[++i];
    else throw new Error(`Invalid argument ${args[i]}`);
  }
  const names = (opt.profiles || 'off,low,high,budget-512,budget-2048').split(',');
  const family = opt.family || opt.recipe;
  if (!['glm', 'deepseek', 'qwen'].includes(family)) throw new Error('Specify --family glm|deepseek|qwen');
  names.forEach(name => profile(name, family));
  const concurrency = (opt.concurrency || '1,4').split(',').map(Number);
  const repeats = Number(opt.repeats || 1), maxTokens = Number(opt['max-tokens'] || 4096);
  if (!opt.recipe || !concurrency.every(c => [1,2,4,6,8].includes(c)) || !Number.isInteger(repeats) || repeats < 1 || repeats > 5 || !Number.isInteger(maxTokens) || maxTokens < 64 || maxTokens > 16384) throw new Error('Invalid recipe, concurrency, repeats, or max-tokens');
  const corpusPath = path.join(path.dirname(fileURLToPath(import.meta.url)), 'corpus.json');
  const corpusBytes = fs.readFileSync(corpusPath), corpus = JSON.parse(corpusBytes);
  const cases = opt.cases ? corpus.cases.filter(c => opt.cases.split(',').includes(c.id)) : corpus.cases;
  if (!cases.length) throw new Error('No cases selected');
  const plan = { recipe: opt.recipe, family, profiles: names, profile_bodies: Object.fromEntries(names.map(name=>[name,profile(name,family)])), concurrency, repeats, max_tokens: maxTokens, cases: cases.map(c => c.id), corpus_sha256: crypto.createHash('sha256').update(corpusBytes).digest('hex') };
  if (!opt.execute) { console.log(JSON.stringify(plan, null, 2)); return; }
  const base = process.env.VLLM_BASE_URL || 'http://127.0.0.1:18000';
  const url = new URL(base);
  if (url.protocol !== 'http:' || !['127.0.0.1','localhost','[::1]'].includes(url.hostname) || url.pathname !== '/' || url.username || url.password || url.search || url.hash) throw new Error('Endpoint must be a loopback HTTP origin');
  const key = process.env.VLLM_API_KEY;
  if (!key) throw new Error('VLLM_API_KEY required in environment');
  const models = await fetch(`${base}/v1/models`, { headers: { Authorization: `Bearer ${key}` }, redirect: 'error', signal: AbortSignal.timeout(30000) }).then(r => r.json());
  const model = process.env.VLLM_MODEL || models.data?.[0]?.id;
  if (!model || !models.data?.some(m => m.id === model)) throw new Error('Model not served');
  const output = path.resolve(opt.output || `artifacts/ai-comparison/${opt.recipe}-${new Date().toISOString().replaceAll(':','-')}`);
  fs.mkdirSync(output, { recursive: true });
  if (fs.existsSync(path.join(output, 'manifest.json'))) throw new Error('Refusing to overwrite an existing run');
  const manifest = { ...plan, model, started: new Date().toISOString(), recipe_revision: opt.revision || null, cache_policy: 'prefix caching left enabled; fixed per-condition system marker prevents cross-condition prefix reuse; warmup excluded', temperature: 0, note: 'No constrained decoding; JSON obedience scored separately. Prose needs human review. Retokenized channel counts are estimates, not native usage.' };
  fs.writeFileSync(path.join(output, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  const warmup = await stream(base, key, { model, messages: [{role:'user',content:'Reply only READY.'}], ...profile('off'), max_tokens: 16, temperature: 0, stream: true, stream_options:{include_usage:true} });
  fs.writeFileSync(path.join(output, 'warmup.json'), JSON.stringify(warmup, null, 2));
  let errors = 0;
  for (const name of names) for (const c of concurrency) for (let repeat = 1; repeat <= repeats; repeat++) {
    let unsupported = false;
    for (let offset = 0; offset < cases.length; offset += c) {
      const batchStart = performance.now();
      const batch = await Promise.all(cases.slice(offset, offset + c).map(async test => {
        const id = `${name}-c${c}-r${repeat}-${test.id}`;
        const marker = crypto.createHash('sha256').update(`${name}/${c}/${repeat}`).digest('hex').slice(0,24);
        const body = { model, messages: [{ role:'system', content:`Reference ${marker}.\n${corpus.system}` }, { role:'user', content:test.prompt }], ...profile(name,family), max_tokens:maxTokens, temperature:0, top_p:1, stream:true, stream_options:{ include_usage:true } };
        try {
          const result = await stream(base, key, body);
          const record = { id, case_id:test.id, kind:test.kind, profile:name, concurrency:c, repeat, request:body, ...result, validation:validate(test,result.answer,result.finish_reason) };
          fs.writeFileSync(path.join(output, `${id}.json`), JSON.stringify(record, null, 2) + '\n');
          console.log(JSON.stringify({ id, tokens:result.usage.completion_tokens, decode:result.decode_tokens_per_s, elapsed_s:result.elapsed_ms / 1000, finish:result.finish_reason, pass:record.validation.exact_pass }));
          return record;
        } catch (error) {
          errors++;
          const record = { id, case_id:test.id, profile:name, concurrency:c, repeat, error:error.message.replaceAll(key,'[REDACTED]') };
          fs.writeFileSync(path.join(output, `${id}.json`), JSON.stringify(record,null,2)+'\n');
          console.log(JSON.stringify(record));
          if (/HTTP 4\d\d/.test(error.message)) unsupported = true;
          return record;
        }
      }));
      const batchMs = performance.now() - batchStart;
      // Post-run tokenization does not interfere with the concurrent inference batch.
      for (const r of batch.filter(r => !r.error)) {
        r.reasoning_tokens_native = r.usage.completion_tokens_details?.reasoning_tokens ?? null;
        r.reasoning_tokens_retokenized = await tokenize(base,key,model,r.reasoning);
        r.answer_tokens_retokenized = await tokenize(base,key,model,r.answer);
        const requestedBudget = r.request.thinking_token_budget;
        r.reasoning_control = {
          thinking_off_verified: name === 'off' ? r.reasoning.length === 0 : null,
          requested_budget: requestedBudget ?? null,
          native_budget_within_limit: requestedBudget === undefined || r.reasoning_tokens_native === null ? null : r.reasoning_tokens_native <= requestedBudget,
          // Native details are absent on some recipes. Never label retokenization
          // as proof of enforcement; preserve it for source/probe-assisted review.
          budget_accounting: requestedBudget === undefined ? 'not-requested' : r.reasoning_tokens_native === null ? 'native-count-unavailable' : 'native-count',
        };
        if ((name === 'off' && r.reasoning.length > 0) || r.reasoning_control.native_budget_within_limit === false) {
          r.control_error = 'Reasoning control was not honored'; errors++;
        }
        r.answer_decode_tokens_per_s_estimate = r.answer_duration_ms > 0 && r.answer_tokens_retokenized > 1 ? (r.answer_tokens_retokenized - 1) * 1000 / r.answer_duration_ms : null;
        r.reasoning_decode_tokens_per_s_estimate = r.reasoning_duration_ms > 0 && r.reasoning_tokens_retokenized > 1 ? (r.reasoning_tokens_retokenized - 1) * 1000 / r.reasoning_duration_ms : null;
        fs.writeFileSync(path.join(output, `${r.id}.json`), JSON.stringify(r,null,2)+'\n');
      }
      fs.appendFileSync(path.join(output,'batches.jsonl'),JSON.stringify({profile:name,concurrency:c,repeat,ids:batch.map(r=>r.id),elapsed_ms:batchMs,aggregate_tokens_per_s:batch.some(r=>r.error)?null:batch.reduce((n,r)=>n+r.usage.completion_tokens,0)*1000/batchMs})+'\n');
      if (unsupported) break;
    }
  }
  fs.writeFileSync(path.join(output,'complete.json'),JSON.stringify({completed:new Date().toISOString(),status:errors?'completed-with-errors':'completed',errors})+'\n');
  if (errors) process.exitCode = 1;
  console.log(`Saved ${output}`);
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(e => { console.error(e.message); process.exitCode = 1; });
