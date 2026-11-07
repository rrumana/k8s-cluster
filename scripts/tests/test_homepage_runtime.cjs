const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const runtime = path.resolve(__dirname, "../../cluster/apps/productivity/homepage/runtime");
const source = fs.readFileSync(path.join(runtime, "widget-resilience.js"), "utf8");
const endpoint = "/api/services/proxy?group=Nodes&service=eva-1&index=0&endpoint=query&query=cpu";
const ok = (data = { value: 42 }) => () => Response.json(data);
const failed = () => Response.json({ error: "upstream unavailable" }, { status: 503 });

function browser() {
  let clock = 1000000;
  let replies = [ok()];
  let badge;
  const calls = [];
  const timers = [];
  const card = { dataset: {} };
  const tags = { querySelector: () => badge, prepend: (element) => { badge = element; } };
  const element = { querySelector: (selector) => selector === ".service-card" ? card : tags };
  class Clock extends Date { static now() { return clock; } }
  const window = { fetch: async (input, init) => {
    calls.push({ input, init });
    if (init?.signal?.aborted) throw init.signal.reason;
    const reply = replies.length > 1 ? replies.shift() : replies[0];
    return reply();
  } };
  const document = {
    querySelectorAll: () => [element],
    createElement: () => ({ setAttribute() {}, remove() { badge = undefined; } }),
    addEventListener() {},
  };
  const context = vm.createContext({ window, document, Date: Clock, URL, Response, AbortSignal,
    location: { href: "http://dashboard.test/", origin: "http://dashboard.test" },
    CSS: { escape: (value) => value },
    setTimeout: (callback) => { callback(); }, setInterval: (callback) => timers.push(callback) });
  vm.runInContext(source, context);
  return { window, card, calls, badge: () => badge,
    replies: (...values) => { replies = values; },
    advance: (milliseconds) => { clock += milliseconds; timers.forEach((callback) => callback()); } };
}

test("a transient upstream failure is retried without replacing valid metrics", async () => {
  const b = browser(); b.replies(failed, ok());
  assert.deepEqual(await (await b.window.fetch(endpoint)).json(), { value: 42 });
  assert.equal(b.calls.length, 2); assert.equal(b.card.dataset.metricsState, "fresh");
});

test("an error payload inside HTTP 200 also gets retried", async () => {
  const b = browser(); b.replies(ok({ error: "upstream failed" }), ok());
  assert.deepEqual(await (await b.window.fetch(endpoint)).json(), { value: 42 });
  assert.equal(b.calls.length, 2);
});

test("recent successful data is retained and explicitly marked stale", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(failed);
  const response = await b.window.fetch(endpoint);
  assert.deepEqual(await response.json(), { value: 42 });
  assert.equal(response.headers.get("X-Homepage-Metrics-State"), "stale");
  assert.equal(b.card.dataset.metricsState, "stale"); assert.equal(b.badge().textContent, "Stale");
  assert.equal(b.calls.length, 4);
});

test("stale data expires on the clock even without another widget poll", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(failed);
  await b.window.fetch(endpoint); b.advance(120001);
  assert.equal(b.card.dataset.metricsState, "unavailable");
  assert.equal(b.badge().textContent, "Unavailable");
  assert.equal((await b.window.fetch(endpoint)).status, 503);
});

test("recovery clears the stale badge and replaces the old values", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(failed); await b.window.fetch(endpoint);
  b.replies(ok({ value: 99 }));
  assert.deepEqual(await (await b.window.fetch(endpoint)).json(), { value: 99 });
  assert.equal(b.card.dataset.metricsState, "fresh"); assert.equal(b.badge(), undefined);
});

test("a fresh sibling metric does not disguise another metric's failure", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(failed); await b.window.fetch(endpoint);
  b.replies(ok()); await b.window.fetch(endpoint.replace("query=cpu", "query=ram"));
  assert.equal(b.card.dataset.metricsState, "stale");
});

test("cached values cannot cross metric query boundaries", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(failed);
  assert.equal((await b.window.fetch(endpoint.replace("query=cpu", "query=ram"))).status, 503);
  assert.equal(b.card.dataset.metricsState, "unavailable");
});

test("configuration and authentication failures are not repeatedly requested", async () => {
  const b = browser(); b.replies(() => Response.json({ error: "denied" }, { status: 403 }));
  assert.equal((await b.window.fetch(endpoint)).status, 403); assert.equal(b.calls.length, 1);
});

test("caller cancellation is respected without retries or stale responses", async () => {
  const b = browser(); await b.window.fetch(endpoint); const controller = new AbortController(); controller.abort();
  await assert.rejects(b.window.fetch(endpoint, { signal: controller.signal }));
  assert.equal(b.calls.length, 2);
});

test("POST and non-widget requests pass through untouched", async () => {
  const b = browser(); b.replies(failed);
  assert.equal((await b.window.fetch(endpoint, { method: "POST" })).status, 503);
  assert.equal((await b.window.fetch("/api/revalidate")).status, 503);
  assert.equal(b.calls.length, 2); assert.equal(b.card.dataset.metricsState, undefined);
});

test("network errors can use recent data, but oversized replies are not cached", async () => {
  const b = browser(); await b.window.fetch(endpoint); b.replies(() => { throw new TypeError("network lost"); });
  assert.deepEqual(await (await b.window.fetch(endpoint)).json(), { value: 42 });
  const c = browser(); c.replies(ok({ value: "x".repeat(2 * 1024 * 1024 + 1) }));
  await c.window.fetch(endpoint); c.replies(failed);
  assert.equal((await c.window.fetch(endpoint)).status, 503);
});

test("idle connections expire after endpoint replacement while active requests survive", async () => {
  const http = require("node:http");
  let generation = 1;
  let serial = 0;
  const server = http.createServer((request, response) => {
    request.socket.generation ??= generation;
    request.socket.serial ??= ++serial;
    const finish = () => {
      response.writeHead(request.socket.generation === generation ? 200 : 502,
        { "Content-Type": "text/plain", "X-Connection": String(request.socket.serial) });
      response.end("sample");
    };
    if (request.url === "/slow") setTimeout(finish, 6000); else finish();
  });
  server.keepAliveTimeout = 60000;
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const agents = [];
  function request(agent, route = "/") {
    return new Promise((resolve, reject) => {
      const request = http.get({ host: "127.0.0.1", port: server.address().port, path: route, agent }, (response) => {
        response.resume();
        response.on("end", () => resolve({ status: response.statusCode, connection: response.headers["x-connection"] }));
      });
      request.on("error", reject);
    });
  }
  try {
    const baseline = new http.Agent({ keepAlive: true }); agents.push(baseline);
    assert.equal((await request(baseline)).status, 200);
    generation += 1;
    assert.equal((await request(baseline)).status, 502, "the original pool retains the retired endpoint");
    baseline.destroy();
    require(path.join(runtime, "agent-policy.cjs"));
    const fixed = new http.Agent({ keepAlive: true, timeout: 25000 }); agents.push(fixed);
    const first = await request(fixed);
    assert.equal((await request(fixed)).connection, first.connection, "fresh connections are still reusable");
    generation += 1;
    await new Promise((resolve) => setTimeout(resolve, 5500));
    const second = await request(fixed);
    assert.equal(second.status, 200); assert.notEqual(second.connection, first.connection);
    assert.equal((await request(fixed, "/slow")).status, 200, "the idle timeout must not truncate active requests");
  } finally {
    agents.forEach((agent) => agent.destroy()); server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});
