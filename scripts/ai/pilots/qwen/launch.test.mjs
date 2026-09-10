import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const launcher = path.join(here, 'launch.py');

// Parse and execute only the launcher's json import and ple_overrides function.
// None of its model, RDMA, environment, resource-limit, or execvp code is run.
const harness = String.raw`
import ast, json, pathlib, sys
tree = ast.parse(pathlib.Path(sys.argv[1]).read_text(), filename=sys.argv[1])
selected = []
for node in tree.body:
    if isinstance(node, ast.Import) and any(alias.name == "json" for alias in node.names):
        selected.append(node)
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "ple_overrides":
        selected.append(node)
if len(selected) != 2:
    raise SystemExit("could not uniquely extract json import and ple_overrides")
module = ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[]))
namespace = {}
exec(compile(module, sys.argv[1], "exec"), namespace)
print(namespace["ple_overrides"](json.loads(sys.argv[2])))
`;

function group(bits, suffix = '') {
  return {
    [`ple${suffix}`]: {
      weights: { num_bits: bits },
      targets: [`model.language_model.layers.1.ple.ple_embedding.ngram_embedding${suffix}`],
    },
  };
}

function invoke(config) {
  return spawnSync('python3', ['-c', harness, launcher, JSON.stringify(config)], {
    encoding: 'utf8',
    env: {},
  });
}

function config(groups, declared) {
  const text = {};
  if (declared !== undefined) text.ple_embedding_dtype = declared;
  return { text_config: text, quantization_config: { config_groups: groups } };
}

test('derives the nested FP8 override from the pinned missing-dtype 8-bit group', () => {
  const result = invoke(config(group(8)));
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), {
    text_config: { ple_embedding_dtype: 'float8_e4m3fn' },
  });
});

test('accepts an already declared FP8 alias and emits the canonical dtype', () => {
  const result = invoke(config(group(8), 'fp8'));
  assert.equal(result.status, 0, result.stderr);
  assert.equal(JSON.parse(result.stdout).text_config.ple_embedding_dtype, 'float8_e4m3fn');
});

test('rejects a missing PLE bit-width group', () => {
  const result = invoke(config({}));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /unambiguous FP8 PLE group, got set\(\)/);
});

test('rejects ambiguous PLE bit widths', () => {
  const result = invoke(config({ ...group(8, '-a'), ...group(4, '-b') }));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /unambiguous FP8 PLE group/);
  assert.match(result.stderr, /8/);
  assert.match(result.stderr, /4/);
});

test('rejects a 4-bit PLE group for the immutable 8-bit NVIDIA pin', () => {
  const result = invoke(config(group(4)));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /unambiguous FP8 PLE group/);
  assert.match(result.stderr, /4/);
});

test('rejects a declared dtype that conflicts with the pinned FP8 table', () => {
  const result = invoke(config(group(8), 'nvfp4'));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /PLE dtype conflicts with the pinned FP8 table: nvfp4/);
});
