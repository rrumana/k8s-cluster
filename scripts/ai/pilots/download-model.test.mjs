import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const deepseek = path.join(here, 'deepseek', 'download-model.sh');
const qwen = path.join(here, 'qwen', 'download-model.sh');
const deepseekRevision = '86f746b36186f0e567729a5c06a8c918caba82a9';
const qwenRevision = 'fc694b54fb0174e0913e6adf86691ef85a4ead47';

function sandbox(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ai-model-verify-test-'));
  // Cleanup is deliberately limited to the exact directory created above.
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

function writeJson(filename, value) {
  fs.writeFileSync(filename, `${JSON.stringify(value)}\n`);
}

function writeSafetensors(filename, truncate = false) {
  const header = Buffer.from(JSON.stringify({ weight: { dtype: 'F32', shape: [1], data_offsets: [0, 4] } }));
  const prefix = Buffer.alloc(8);
  prefix.writeBigUInt64LE(BigInt(header.length));
  const complete = Buffer.concat([prefix, header, Buffer.alloc(4)]);
  fs.writeFileSync(filename, truncate ? complete.subarray(0, complete.length - 1) : complete);
}

function run(script, root) {
  return spawnSync(script, ['--serving-stopped', '--verify-only'], {
    encoding: 'utf8',
    env: { ...process.env, MODEL_ROOT: root },
  });
}

function makeDeepseek(root, truncate = false) {
  const model = path.join(root, 'DeepSeek-V4-Flash-Vision-Exp');
  fs.mkdirSync(path.join(model, 'encoding'), { recursive: true });
  writeJson(path.join(model, 'config.json'), {});
  writeJson(path.join(model, 'model.safetensors.index.json'), { weight_map: { weight: 'model.safetensors' } });
  fs.writeFileSync(path.join(model, 'encoding', 'encoding_dsv4.py'), '# synthetic fixture\n');
  writeSafetensors(path.join(model, 'model.safetensors'), truncate);
  return model;
}

function makeQwen(root, truncate = false) {
  const model = path.join(root, 'Qwen3.8-Flash-Next-NVFP4-pilot');
  fs.mkdirSync(model, { recursive: true });
  const layer = { quant_algo: 'FP8_PB_WO', group_size: 128 };
  writeJson(path.join(model, 'config.json'), {
    text_config: { num_hidden_layers: 48 },
    quantization_config: { quantized_layers: { 'mtp.layers.0.mlp.experts': layer } },
  });
  writeJson(path.join(model, 'hf_quant_config.json'), {
    quantization: { quantized_layers: { 'mtp.layers.0.mlp.experts': layer } },
  });
  writeJson(path.join(model, 'model.safetensors.index.json'), { weight_map: { weight: 'model.safetensors' } });
  writeSafetensors(path.join(model, 'model.safetensors'), truncate);
  return model;
}

test('DeepSeek verify-only publishes the pinned marker for a valid offline fixture', t => {
  const root = sandbox(t);
  const model = makeDeepseek(root);
  const result = run(deepseek, root);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(fs.readFileSync(path.join(model, '.ready'), 'utf8').trim(), deepseekRevision);
});

test('DeepSeek verify-only rejects a truncated shard without publishing ready', t => {
  const root = sandbox(t);
  const model = makeDeepseek(root, true);
  const result = run(deepseek, root);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /invalid safetensors shard|wrong size/);
  assert.equal(fs.existsSync(path.join(model, '.ready')), false);
});

test('Qwen verify-only is offline, idempotently aliases MTP, and publishes ready', t => {
  const root = sandbox(t);
  const model = makeQwen(root);
  for (let attempt = 0; attempt < 2; attempt++) {
    const result = run(qwen, root);
    assert.equal(result.status, 0, result.stderr);
    assert.equal(fs.readFileSync(path.join(model, '.ready'), 'utf8').trim(), qwenRevision);
  }
  for (const [filename, key] of [['config.json', 'quantization_config'], ['hf_quant_config.json', 'quantization']]) {
    const config = JSON.parse(fs.readFileSync(path.join(model, filename), 'utf8'))[key];
    const layers = config.quantized_layers;
    assert.equal(layers['mtp.layers.0.mlp.experts'].quant_algo, 'FP8_BLOCK_SCALES');
    assert.equal(layers['mtp.layers.48.mlp.experts'].quant_algo, 'FP8_BLOCK_SCALES');
    assert.equal(Object.keys(layers).filter(name => name === 'mtp.layers.48.mlp.experts').length, 1);
  }
});

test('Qwen verify-only rejects a truncated shard without publishing ready', t => {
  const root = sandbox(t);
  const model = makeQwen(root, true);
  const result = run(qwen, root);
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /invalid safetensors shard|wrong size/);
  assert.equal(fs.existsSync(path.join(model, '.ready')), false);
});
