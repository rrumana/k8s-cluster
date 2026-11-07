// Homepage's native hideErrors option removes the whole widget. Instead, retry
// read-only widget requests and retain recent successful data with a stale badge.
// No credentials or responses are written to browser storage.
(() => {
  if (window.homepageMetricsResilience) return;
  window.homepageMetricsResilience = true;

  const originalFetch = window.fetch.bind(window);
  const recent = new Map();
  const states = new Map();
  const staleLimit = 120000;
  const entryLimit = 256;
  const responseLimit = 2 * 1024 * 1024;
  const cacheLimit = 16 * 1024 * 1024;
  let cacheBytes = 0;

  function forget(key) {
    const cached = recent.get(key);
    if (cached) cacheBytes -= cached.text.length * 2;
    recent.delete(key);
  }

  function mark(url, state, lastSuccess) {
    const key = url.href;
    const service = url.searchParams.get("service");
    if (!service) return;
    states.delete(key);
    states.set(key, { service, state, lastSuccess, checked: Date.now() });
    for (const [k, value] of states) {
      if (Date.now() - value.checked > 600000 || states.size > entryLimit) states.delete(k);
    }
    const failed = [...states.values()].filter((s) => s.service === service && s.state !== "fresh");
    const status = failed.some((s) => s.state === "unavailable") ? "unavailable" : failed.length ? "stale" : "fresh";
    document.querySelectorAll(`.service[data-name="${CSS.escape(service)}"]`).forEach((element) => {
      const card = element.querySelector(".service-card");
      const tags = element.querySelector(".service-tags");
      if (!card || !tags) return;
      card.dataset.metricsState = status;
      let badge = tags.querySelector(".homepage-metric-state");
      if (status === "fresh") {
        badge?.remove();
        return;
      }
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "homepage-metric-state";
        badge.setAttribute("role", "status");
        tags.prepend(badge);
      }
      badge.textContent = status === "stale" ? "Stale" : "Unavailable";
      const oldest = Math.min(...failed.map((s) => s.lastSuccess || Date.now()));
      badge.title = status === "stale"
        ? `Metrics are retrying; last successful update ${new Date(oldest).toLocaleTimeString()}.`
        : "Metrics are unavailable. Application health is shown separately.";
      badge.setAttribute("aria-label", badge.title);
    });
  }

  function remember(key, text) {
    if (text.length > responseLimit) return;
    forget(key);
    recent.set(key, { text, at: Date.now() });
    cacheBytes += text.length * 2;
    // Both entry count and per-response size are bounded; expired entries leave
    // memory on the next request, including after returning from a hidden tab.
    for (const [k, value] of recent) {
      if (Date.now() - value.at > staleLimit || recent.size > entryLimit || cacheBytes > cacheLimit) forget(k);
    }
  }

  window.fetch = async function (input, init) {
    const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url, location.href);
    const method = (init?.method || input?.method || "GET").toUpperCase();
    if (url.origin !== location.origin || url.pathname !== "/api/services/proxy" || method !== "GET") {
      return originalFetch(input, init);
    }

    let response;
    let failure;
    const callerSignal = init?.signal || input?.signal;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const signal = callerSignal
          ? AbortSignal.any([callerSignal, AbortSignal.timeout(8000)])
          : AbortSignal.timeout(8000);
        response = await originalFetch(input, { ...init, signal });
        const text = await response.clone().text();
        let data;
        try { data = JSON.parse(text); } catch { data = { error: "Invalid JSON response" }; }
        if (response.ok && data !== null && !data?.error) {
          remember(url.href, text);
          mark(url, "fresh");
          return response;
        }
        failure = new Error(`Widget request failed (${response.status})`);
        // Configuration/auth errors need correction rather than repeated calls.
        if (response.status >= 400 && response.status < 500 && ![408, 429].includes(response.status)) break;
      } catch (error) {
        if (callerSignal?.aborted) throw error;
        failure = error;
      }
      if (attempt < 2) await new Promise((resolve) => setTimeout(resolve, 300 * (attempt + 1) + Math.random() * 200));
    }

    const cached = recent.get(url.href);
    if (cached && Date.now() - cached.at <= staleLimit) {
      mark(url, "stale", cached.at);
      return new Response(cached.text, {
        status: 200,
        headers: { "Content-Type": "application/json", "X-Homepage-Metrics-State": "stale" },
      });
    }
    forget(url.href);
    mark(url, "unavailable");
    if (response) return response;
    throw failure;
  };

  // Expire displayed stale values even if this particular widget does not poll.
  function expire() {
    for (const [key, value] of states) {
      if (value.state === "stale" && Date.now() - value.lastSuccess > staleLimit) {
        forget(key);
        mark(new URL(key), "unavailable", value.lastSuccess);
      }
    }
  }
  setInterval(expire, 1000);
  document.addEventListener("visibilitychange", expire);
})();
