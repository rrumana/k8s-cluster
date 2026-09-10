import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const helper = path.join(here, 'capacity.mjs');
const corpus = JSON.parse(fs.readFileSync(path.join(here, 'corpus.json')));
const expected = corpus.cases.find(item => item.id === 'json-event-reduction').expected;
const mockKey = 'synthetic-capacity-test-key-do-not-print';

function sandbox(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'capacity-helper-test-'));
  // Cleanup is deliberately restricted to this test-created directory.
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

function tokenCount(messages) {
  const bytes = Buffer.byteLength(messages.map(message => `${message.role}\n${message.content}\n`).join(''));
  return Math.floor(bytes / 4) + 17;
}

async function mockServer(t, advertisedMax = 8192) {
  const calls = { models: 0, tokenize: 0, chat: 0, authorizations: [] };
  const server = http.createServer(async (request, response) => {
    calls.authorizations.push(request.headers.authorization);
    if (request.method === 'GET' && request.url === '/v1/models') {
      calls.models++;
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ data: [{ id: 'mock-model', max_model_len: advertisedMax }] }));
      return;
    }
    let raw = '';
    for await (const chunk of request) raw += chunk;
    const body = raw ? JSON.parse(raw) : {};
    if (request.method === 'POST' && request.url === '/tokenize') {
      calls.tokenize++;
      assert.equal(body.add_generation_prompt, true);
      assert.equal(body.chat_template_kwargs.reasoning_effort, 'low');
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify({ count: tokenCount(body.messages) }));
      return;
    }
    if (request.method === 'POST' && request.url === '/v1/chat/completions') {
      calls.chat++;
      assert.equal(body.stream, true);
      assert.equal(body.max_tokens, 2048);
      const promptTokens = tokenCount(body.messages);
      response.writeHead(200, { 'Content-Type': 'text/event-stream' });
      response.write(`data: ${JSON.stringify({ choices: [{ delta: { reasoning_content: 'brief reasoning' } }] })}\n\n`);
      response.write(`data: ${JSON.stringify({ choices: [{ delta: { content: JSON.stringify(expected) }, finish_reason: 'stop' }] })}\n\n`);
      response.end(`data: ${JSON.stringify({ choices: [], usage: { prompt_tokens: promptTokens, completion_tokens: 64, completion_tokens_details: { reasoning_tokens: 2 } } })}\n\ndata: [DONE]\n\n`);
      return;
    }
    response.writeHead(404).end();
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  return { calls, base: `http://127.0.0.1:${server.address().port}` };
}

function execute(base, target, output) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [helper, 'qwen', String(target), output, '--execute'], {
      env: { ...process.env, VLLM_BASE_URL: base, VLLM_API_KEY: mockKey, VLLM_MODEL: 'mock-model' },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stdout = '', stderr = '';
    child.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk; });
    child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    child.on('error', reject);
    child.on('close', (status, signal) => resolve({ status, signal, stdout, stderr }));
  });
}

test('sizes near target and saves an exact streamed capacity result', async t => {
  const root = sandbox(t);
  const output = path.join(root, 'result.json');
  const { calls, base } = await mockServer(t, 8192);
  const result = await execute(base, 6000, output);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.signal, null);
  assert.ok(calls.tokenize >= 3 && calls.tokenize <= 14);
  assert.equal(calls.chat, 1);
  assert.ok(calls.authorizations.every(value => value === `Bearer ${mockKey}`));
  const recordText = fs.readFileSync(output, 'utf8');
  const record = JSON.parse(recordText);
  assert.ok(record.actual_prompt_tokens_native >= 6000 - 128);
  assert.ok(record.actual_prompt_tokens_native <= 6000);
  assert.equal(record.actual_prompt_tokens_native, record.actual_prompt_tokens_tokenize);
  assert.equal(record.validation.capacity_prompt_pass, true);
  assert.equal(record.validation.exact_pass, true);
  assert.equal(record.validation.truncated, false);
  assert.equal(record.result.answer, JSON.stringify(expected));
  assert.equal(Object.hasOwn(record, 'request'), false);
  assert.equal(recordText.includes(mockKey), false);
  assert.equal(result.stdout.includes(mockKey), false);
  assert.equal(result.stderr.includes(mockKey), false);
  const summary = JSON.parse(result.stdout.trim());
  assert.equal(summary.exact_pass, true);
  assert.equal(summary.capacity_prompt_pass, true);
});

test('rejects target plus completion above advertised context before tokenization', async t => {
  const root = sandbox(t);
  const output = path.join(root, 'overflow.json');
  const { calls, base } = await mockServer(t, 6000);
  const result = await execute(base, 4096, output);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /exceeds advertised max_model_len 6000/);
  assert.equal(calls.models, 1);
  assert.equal(calls.tokenize, 0);
  assert.equal(calls.chat, 0);
  assert.equal(fs.existsSync(output), false);
  assert.equal(result.stderr.includes(mockKey), false);
});

test('refuses to overwrite an existing result before any API request', async t => {
  const root = sandbox(t);
  const output = path.join(root, 'existing.json');
  fs.writeFileSync(output, 'sentinel\n');
  const { calls, base } = await mockServer(t, 8192);
  const result = await execute(base, 6000, output);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Refusing to overwrite/);
  assert.equal(fs.readFileSync(output, 'utf8'), 'sentinel\n');
  assert.equal(calls.authorizations.length, 0);
  assert.equal(result.stderr.includes(mockKey), false);
});
