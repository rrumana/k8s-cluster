#!/usr/bin/env node
import assert from 'node:assert/strict';
import { ForgeClient, isEligibleRenovatePullRequest } from './promoter.mjs';

const calls = [];
const replies = [];
const fakeFetch = async (url, options) => {
  calls.push({ url, options });
  const next = replies.shift();
  assert.notEqual(next, undefined, `Unexpected API request: ${url}`);
  return new Response(typeof next.body === 'string' ? next.body : JSON.stringify(next.body), { status: next.status ?? 200 });
};
const client = new ForgeClient('test-token', 'rcrumana/k8s-cluster', 'https://forge.invalid/api/v1/', { platform: 'gitea', fetchImpl: fakeFetch });
replies.push({ body: Array.from({ length: 50 }, (_, number) => ({ number })) }, { body: [{ number: 50 }] });
assert.equal((await client.listPullRequests('open')).length, 51);
assert.match(calls[0].url, /limit=50&page=1$/);
assert.match(calls[1].url, /page=2$/);
assert.equal(calls[0].options.headers.Authorization, 'token test-token');
assert.equal(calls[0].options.headers['X-GitHub-Api-Version'], undefined);
replies.push({ body: Array.from({ length: 50 }, (_, i) => ({ filename: `file-${i}` })) }, { body: [{ filename: 'last-file' }] });
assert.equal((await client.listChangedFiles(4)).length, 51);
replies.push({ body: { statuses: [{ context: 'other', status: 'failure' }, { context: 'renovate/artifacts-promoted', status: 'success' }] } });
assert.equal(await client.getPromotionStatus('abcdef'), 'success');
// A new Gitea PR has no checks yet; its combined-status endpoint returns null.
for (const body of [{ statuses: null }, { statuses: [] }, {}]) {
  replies.push({ body });
  assert.equal(await client.getPromotionStatus('new-commit'), null);
}
replies.push({ body: { statuses: { context: 'unexpected-shape' } } });
await assert.rejects(client.getPromotionStatus('bad-response'), /Unexpected commit status response/);
replies.push({ body: { type: 'file', encoding: 'base64', content: Buffer.from('image: example:v2\n').toString('base64'), raw_url: 'https://untrusted.invalid/never-fetch' } });
assert.equal(await client.getFile('folder/a b.yaml', 'renovate/update'), 'image: example:v2\n');
assert.match(calls.at(-1).url, /folder\/a%20b.yaml\?ref=renovate%2Fupdate$/);
assert.ok(calls.every(({ url }) => url.startsWith('https://forge.invalid/api/v1/')));
replies.push({ status: 404, body: { message: 'not found' } });
assert.equal(await client.getFile('removed.yaml', 'abcdef'), null);
replies.push({ body: { type: 'symlink', encoding: 'base64', content: '' } });
await assert.rejects(client.getFile('symlink', 'abcdef'), /base64 file content/);
replies.push({ status: 201, body: { status: 'success' } });
await client.setStatus('abcdef', 'success', 'Verified artifact digests');
assert.equal(calls.at(-1).options.method, 'POST');
assert.deepEqual(JSON.parse(calls.at(-1).options.body), { state: 'success', context: 'renovate/artifacts-promoted', description: 'Verified artifact digests' });

const github = new ForgeClient('test-token', 'owner/repo', 'https://github.invalid', { fetchImpl: fakeFetch });
replies.push({ body: 'original raw content\n' });
assert.equal(await github.getFile('a.yaml', 'sha'), 'original raw content\n');
assert.equal(calls.at(-1).options.headers.Authorization, 'Bearer test-token');
assert.equal(calls.at(-1).options.headers['X-GitHub-Api-Version'], '2022-11-28');
replies.push({ body: { statuses: [{ context: 'renovate/artifacts-promoted', state: 'failure' }] } });
assert.equal(await github.getPromotionStatus('sha'), 'failure');
assert.throws(() => new ForgeClient('x', 'x', 'https://example.invalid', { platform: 'unsupported' }), /Unsupported/);

const pr = { user: { login: 'renovate-bot' }, head: { ref: 'renovate/update', repo: { full_name: 'rcrumana/k8s-cluster' } }, base: { ref: 'main' }, state: 'open' };
const options = { allowedAuthor: 'renovate-bot', repository: 'rcrumana/k8s-cluster', recoveryCutoff: 0 };
assert.equal(isEligibleRenovatePullRequest(pr, options), true);
assert.equal(isEligibleRenovatePullRequest({ ...pr, head: { ...pr.head, repo: { full_name: 'attacker/fork' } } }, options), false);
assert.equal(isEligibleRenovatePullRequest({ ...pr, user: { login: 'attacker' } }, options), false);
assert.equal(replies.length, 0);
console.log('Forge API contract, pagination, credential routing and PR trust tests passed.');
