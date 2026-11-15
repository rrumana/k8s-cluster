// Owner-only preview smoke. Creates a test run and creates/cleans up one temporary memory.
// Requires PLAYWRIGHT_CORE_PATH, CHROMIUM_PATH and EXPECTED_IMAGE. The short-lived
// Open WebUI token stays in this process/browser context and is never persisted.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { chromium } = require(process.env.PLAYWRIGHT_CORE_PATH);
const { CHROMIUM_PATH, EXPECTED_IMAGE } = process.env;
const expectedMode = process.env.EXPECTED_RESEARCH_MODE || 'synthetic';
const reportTimeout = Number(process.env.REPORT_TIMEOUT_MS || '120000');
if (!Number.isInteger(reportTimeout) || reportTimeout < 30000 || reportTimeout > 600000) throw new Error('REPORT_TIMEOUT_MS must be 30000 through 600000');
if (!['synthetic', 'unverified'].includes(expectedMode)) throw new Error('EXPECTED_RESEARCH_MODE must be synthetic or unverified');
if (!CHROMIUM_PATH || !EXPECTED_IMAGE) throw new Error('CHROMIUM_PATH and EXPECTED_IMAGE are required');
const kubectl = (args) => execFileSync('kubectl', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 15000 });
const list = JSON.parse(kubectl(['-n', 'ai', 'get', 'pods', '-l', 'app=openwebui', '-o', 'json']));
const pod = list.items.find((p) => p.status.phase === 'Running' && p.status.containerStatuses?.some((c) => c.name === 'openwebui' && c.ready) && p.spec.containers.some((c) => c.name === 'openwebui' && c.image === EXPECTED_IMAGE));
if (!pod) throw new Error('No ready Open WebUI pod with expected immutable image');
const py = "from datetime import timedelta; from open_webui.utils.auth import create_token; print(create_token({'id':'419462d1-74ec-4696-ad97-8dfb88c4cb9f'}, timedelta(minutes=15)))";
const lines = kubectl(['-n', 'ai', 'exec', pod.metadata.name, '-c', 'openwebui', '--', 'python', '-c', py]).trim().split(/\r?\n/);
const token = lines.find((line) => /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(line));
if (!token) throw new Error('Could not acquire ephemeral smoke token');
(async () => {
  const browser = await chromium.launch({ executablePath: CHROMIUM_PATH, headless: true, args: ['--no-sandbox'] });
  try {
    const context = await browser.newContext();
    await context.addInitScript((value) => localStorage.setItem('token', value), token);
    const page = await context.newPage();
    let inboxReads = 0;
    page.on('request', request => { if (request.method() === 'GET' && new URL(request.url()).pathname === '/api/agent-platform-bridge/inbox') inboxReads++; });
    await page.goto('https://chat.rcrumana.xyz/agent-platform?pane=research', { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.getByRole('heading', { name: 'Research', exact: true }).waitFor({ timeout: 30000 });
    const bannerText = expectedMode === 'synthetic' ? 'research replies are synthetic test fixtures' : 'research replies are model-generated and unverified';
    const banner = page.getByRole('status').filter({ hasText: bannerText });
    await banner.waitFor({ timeout: 30000 });
    assert.equal(await page.getByText('Access denied or agent platform unavailable.').count(), 0);
    const modelsStatus = await page.evaluate(async () => {
      const token = localStorage.getItem('token') || '';
      return (await fetch('/api/models', { headers: { authorization: `Bearer ${token}` } })).status;
    });
    assert.equal(modelsStatus, 200, 'normal chat model-list endpoint failed');
    const runMarker = `Preview smoke ${randomUUID()}: Use exactly one short research task to explain why the sky appears blue, citing one official NASA source. Limit the report to 200 words.`;
    await page.locator('#brief').fill(runMarker);
    await page.getByRole('button', { name: 'Start research', exact: true }).click();
    await page.getByRole('heading', { name: runMarker, exact: true }).waitFor({ timeout: 30000 });
    const report = page.getByRole('region', { name: 'Report' });
    try {
      await report.waitFor({ state: 'visible', timeout: reportTimeout });
      await report.getByText(expectedMode === 'synthetic' ? 'Test only' : 'Unverified', { exact: true }).waitFor({ timeout: 10000 });
      await page.getByText('Status: completed', { exact: false }).waitFor({ timeout: 10000 });
    } catch (error) {
      // The uniquely labeled test run may still be executing. Ask the existing
      // UI to cancel it; never silently leave it running after a timeout.
      const cancel = page.getByRole('button', { name: 'Cancel run', exact: true });
      if (await cancel.count() && await cancel.isEnabled()) {
        try {
          await cancel.click();
          await page.getByText(/Status: (cancelling|cancelled)/).waitFor({timeout: 10000});
        } catch { console.error('Test run cancellation could not be confirmed; inspect it before retrying.'); }
      } else if (!(await page.getByText(/Status: (completed|failed|cancelled)/).count())) {
        console.error('Test run state is unknown; inspect it before retrying.');
      }
      throw error;
    }
    await page.goto('https://chat.rcrumana.xyz/agent-platform?pane=assistant', { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.getByRole('heading', { name: 'Assistant', exact: true }).waitFor({ timeout: 30000 });
    await page.getByText('Memory controls are live.', { exact: false }).waitFor({ timeout: 30000 });
    await page.getByRole('region', { name: 'Agent inbox' }).waitFor();
    await page.getByRole('button', { name: 'Schedules', exact: true }).click();
    assert.equal(await page.getByRole('button', { name: 'Create schedule' }).isDisabled(), true);
    await page.getByText('I confirm this brief contains no private information.', { exact: false }).waitFor();
    await page.getByRole('button', { name: 'Memories', exact: true }).click();
    const marker = `preview-smoke-${randomUUID()}`;
    const article = page.locator('article').filter({ hasText: marker });
    let submitted = false;
    try {
      await page.locator('#memory').fill(marker);
      submitted = true;
      await page.getByRole('button', { name: 'Save memory' }).click();
      await article.waitFor({ state: 'visible', timeout: 30000 });
      await article.getByRole('button', { name: 'Confirm', exact: true }).click();
      await article.getByText('Confirmed', { exact: false }).waitFor({ timeout: 30000 });
      await article.getByRole('button', { name: 'Delete', exact: true }).click();
      await article.waitFor({ state: 'detached', timeout: 30000 });
    } finally {
      if (submitted) {
        // A failed refresh can hide a successfully created memory. Remove only
        // our unique fixture if the UI did not finish deleting it.
        const clean = await page.evaluate(async (fixture) => {
          const auth = `Bearer ${localStorage.getItem('token') || ''}`;
          const headers = { authorization: auth };
          const list = await fetch('/api/agent-platform-bridge/memories', { headers });
          if (!list.ok) return false;
          const found = (await list.json()).filter((item) => item.content === fixture);
          for (const item of found) {
            const removed = await fetch(`/api/agent-platform-bridge/memories/${item.id}`, { method: 'DELETE', headers: { ...headers, 'idempotency-key': crypto.randomUUID() } });
            if (!removed.ok) return false;
          }
          return true;
        }, marker);
        assert.equal(clean, true, 'could not clean up temporary preview memory');
      }
    }
    await page.waitForTimeout(500);
    const beforePoll = inboxReads;
    await page.waitForTimeout(11000);
    assert(inboxReads > beforePoll, 'visible Assistant did not refresh the inbox');
    await context.close();
    console.log('Owner preview smoke passed: mode banner, report via SSE, chat models, memory lifecycle, public schedule consent, and live inbox refresh.');
  } finally { await browser.close(); }
})().catch((error) => { console.error('Owner preview smoke failed:', error.message); process.exitCode = 1; });
