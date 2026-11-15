<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { page } from '$app/stores';
  type Run = { id: string; state: { status: string; revision: number; artifact_id?: string | null; request: { brief: string }; instructions: string[] } };
  type Memory = { id: string; content: string; scope: string; confirmed: boolean; expires_at: string | null };
  let access = false, loading = true, error = '', brief = '', instruction = '', memoryText = '', scope = 'private';
  let runs: Run[] = [], memories: Memory[] = [], selected: Run | null = null;
  let artifact: { content: unknown; test_only: boolean } | null = null;
  let controller: AbortController | null = null;
  let streamMessage = '';
  $: pane = $page.url.searchParams.get('pane') === 'assistant' ? 'assistant' : 'research';
  const root = '/api/agent-platform-bridge';
  function reportText(content: unknown): string {
    if (typeof content === 'string') return content;
    if (content && typeof content === 'object' && 'markdown' in content && typeof content.markdown === 'string') return content.markdown;
    return JSON.stringify(content, null, 2);
  }
  async function idempotencySlot(path: string, body: unknown) {
    const data = new TextEncoder().encode(JSON.stringify([path, body]));
    const hash = await crypto.subtle.digest('SHA-256', data);
    return 'agent-platform-idempotency:' + Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
  }
  async function api(path: string, method = 'GET', body?: unknown) {
    const headers: Record<string, string> = { authorization: `Bearer ${localStorage.token || ''}` };
    if (body !== undefined) headers['content-type'] = 'application/json';
    let slot: string | null = null;
    if (method === 'POST' || method === 'DELETE') {
      slot = await idempotencySlot(`${method}:${path}`, body);
      let key = sessionStorage.getItem(slot);
      if (!key) { key = crypto.randomUUID(); sessionStorage.setItem(slot, key); }
      headers['idempotency-key'] = key;
    }
    const res = await fetch(root + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    // A transport failure, 408, 429, or server error may have committed upstream.
    if (slot && (res.ok || (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429))) sessionStorage.removeItem(slot);
    if (!res.ok) throw new Error(`Request failed (${res.status})`);
    return res.status === 204 ? null : res.json();
  }
  async function refresh() {
    try { [runs, memories] = await Promise.all([api('/runs'), api('/memories')]); error = ''; }
    catch (e) { error = e instanceof Error ? e.message : 'Agent platform unavailable'; }
  }
  async function createRun() {
    try {
      selected = await api('/runs', 'POST', { kind: 'research', brief });
      brief = ''; await refresh(); if (selected) void watch(selected.id);
    } catch (e) { error = e instanceof Error ? e.message : 'Could not create run'; }
  }
  async function command(type: string) {
    if (!selected) return;
    try {
      selected = await api(`/runs/${selected.id}/commands`, 'POST', type === 'instruct' ? { type, text: instruction } : { type });
      instruction = ''; await refresh();
    } catch (e) { error = e instanceof Error ? e.message : 'Command failed'; }
  }
  async function loadArtifact(run: Run) {
    artifact = null;
    if (!run.state.artifact_id) return;
    try {
      const result = await api(`/artifacts/${run.state.artifact_id}`);
      if (selected?.id === run.id && selected?.state.artifact_id === run.state.artifact_id) artifact = result;
    } catch (e) { error = e instanceof Error ? e.message : 'Could not load report'; }
  }
  async function selectRun(run: Run) { selected = run; await loadArtifact(run); void watch(run.id); }
  function reconnectDelay(ms: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      if (signal.aborted) { reject(new Error('aborted')); return; }
      const done = () => { signal.removeEventListener('abort', abort); resolve(); };
      const timer = setTimeout(done, ms);
      const abort = () => { clearTimeout(timer); signal.removeEventListener('abort', abort); reject(new Error('aborted')); };
      signal.addEventListener('abort', abort, { once: true });
    });
  }
  async function watch(id: string) {
    controller?.abort(); const current = new AbortController(); controller = current;
    let cursor = '', failures = 0;
    while (!current.signal.aborted && failures < 5) {
      streamMessage = failures ? 'Reconnecting to updates…' : 'Connecting to updates…';
      try {
        const headers: Record<string, string> = { authorization: `Bearer ${localStorage.token || ''}` };
        if (cursor) headers['last-event-id'] = cursor;
        const response = await fetch(`${root}/runs/${id}/events`, { headers, signal: current.signal });
        if (!response.ok || !response.body) throw new Error('Updates unavailable');
        streamMessage = 'Live updates connected';
        const reader = response.body.getReader(), decoder = new TextDecoder(); let pending = '';
        try {
          while (!current.signal.aborted) {
            const { value, done } = await reader.read(); if (done) break;
            pending += decoder.decode(value, { stream: true });
            // Normalize only complete line endings so a split CRLF survives chunk boundaries.
            pending = pending.replace(/\r\n/g, '\n');
            while (pending.includes('\n\n')) {
              const index = pending.indexOf('\n\n'); const event = pending.slice(0, index); pending = pending.slice(index + 2);
              const eventId = event.split('\n').find(line => line.startsWith('id:'))?.slice(3).trim();
              if (event.split('\n').some(line => line.startsWith('data:'))) {
                const updated = await api(`/runs/${id}`);
                if (!current.signal.aborted && selected?.id === id) { selected = updated; await loadArtifact(updated); await refresh(); }
                if (eventId && /^\d+$/.test(eventId)) cursor = eventId;
                failures = 0;
              }
            }
          }
        } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
        if (!current.signal.aborted) throw new Error('Updates disconnected');
      } catch {
        if (current.signal.aborted) return;
        failures++;
        if (failures < 5) {
          try { await reconnectDelay(Math.min(1000 * 2 ** (failures - 1), 8000), current.signal); } catch { return; }
        }
      }
    }
    if (!current.signal.aborted) streamMessage = 'Updates disconnected; select the run to reconnect.';
  }
  async function saveMemory() {
    try { await api('/memories', 'POST', { content: memoryText, scope, provenance: { source: 'owner' } }); memoryText = ''; await refresh(); }
    catch (e) { error = e instanceof Error ? e.message : 'Could not save memory'; }
  }
  async function memoryAction(id: string, action: string) {
    try { await api(`/memories/${id}${action === 'confirm' ? '/confirm' : ''}`, action === 'confirm' ? 'POST' : 'DELETE'); await refresh(); }
    catch (e) { error = e instanceof Error ? e.message : 'Memory action failed'; }
  }
  onMount(async () => {
    try { await api('/access'); access = true; await refresh(); } catch { error = 'Access denied or agent platform unavailable.'; }
    loading = false;
  });
  onDestroy(() => controller?.abort());
</script>
<svelte:head><title>Agent platform</title></svelte:head>
<main class="mx-auto w-full max-w-5xl p-6 space-y-5 overflow-y-auto h-full">
  <h1 class="text-2xl font-semibold">{pane === 'research' ? 'Research' : 'Assistant'}</h1>
  <p role="status" class="rounded-lg border border-amber-500 bg-amber-50 px-4 py-3 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100">
    Owner preview: research replies are synthetic test fixtures; no model or tools run. Memory controls are live. Schedules and proactive inbox are not available yet.
  </p>
  {#if loading}<p>Loading…</p>{:else if !access}<p role="alert">{error}</p>{:else}
    {#if error}<p role="alert" class="text-red-600">{error}</p>{/if}
    <p class="text-sm opacity-70">Run execution and results depend on the agent worker being available.</p>
    {#if pane === 'research'}
      <form class="space-y-2" on:submit|preventDefault={createRun}>
        <label for="brief" class="block font-medium">Research brief</label>
        <textarea id="brief" bind:value={brief} required maxlength="16000" class="w-full rounded border bg-transparent p-2" rows="3"></textarea>
        <button class="rounded bg-black px-4 py-2 text-white dark:bg-white dark:text-black" type="submit">Start research</button>
      </form>
      <h2 class="font-semibold">Runs</h2>
      {#if runs.length === 0}<p>No runs yet.</p>{/if}
      {#each runs as run (run.id)}
        <button class="block w-full rounded border p-3 text-left" on:click={() => selectRun(run)}>{run.state.request.brief} · {run.state.status}</button>
      {/each}
      {#if selected}
        <section class="space-y-3 rounded border p-4">
          <h2 class="font-semibold">{selected.state.request.brief}</h2>
          <p>Status: {selected.state.status} · Revision: {selected.state.revision}</p>
          <p class="text-sm opacity-70">{streamMessage}</p>
          {#if artifact}
            <section class="space-y-2" aria-label="Report">
              <h3 class="font-medium">Report {#if artifact.test_only}<span class="rounded border px-2 py-0.5 text-xs">Test only</span>{/if}</h3>
              <pre class="whitespace-pre-wrap break-words font-sans">{reportText(artifact.content)}</pre>
            </section>
          {/if}
          <h3 class="font-medium">Instructions</h3>
          {#each selected.state.instructions as item}<p class="whitespace-pre-wrap">{item}</p>{/each}
          <form on:submit|preventDefault={() => command('instruct')} class="space-y-2">
            <label for="instruction" class="block">Add instruction</label>
            <textarea id="instruction" bind:value={instruction} required class="w-full rounded border bg-transparent p-2"></textarea>
            <button class="rounded border px-3 py-1" type="submit">Send instruction</button>
          </form>
          <div class="flex flex-wrap gap-2">
            <button class="rounded border px-3 py-1" on:click={() => command('pause')}>Pause</button>
            <button class="rounded border px-3 py-1" on:click={() => command('resume')}>Resume</button>
            <button class="rounded border px-3 py-1" on:click={() => command('cancel')}>Cancel run</button>
          </div>
        </section>
      {/if}
    {:else}
      <h2 class="font-semibold">Memories</h2>
      <p class="text-sm opacity-70">Unconfirmed memories expire after 30 days.</p>
      <form class="space-y-2" on:submit|preventDefault={saveMemory}>
        <label for="memory" class="block">Remember</label>
        <textarea id="memory" bind:value={memoryText} required maxlength="4000" class="w-full rounded border bg-transparent p-2"></textarea>
        <label for="scope">Scope</label>
        <select id="scope" bind:value={scope} class="rounded border bg-transparent p-2"><option value="private">Private</option><option value="public">Public</option></select>
        <button class="rounded border px-3 py-1" type="submit">Save memory</button>
      </form>
      {#each memories as memory (memory.id)}
        <article class="rounded border p-3 space-y-2"><p class="whitespace-pre-wrap">{memory.content}</p><p class="text-sm opacity-70">{memory.scope} · {memory.confirmed ? 'Confirmed' : `Expires ${memory.expires_at}`}</p>
          {#if !memory.confirmed}<button class="rounded border px-3 py-1" on:click={() => memoryAction(memory.id, 'confirm')}>Confirm</button>{/if}
          <button class="rounded border px-3 py-1" on:click={() => memoryAction(memory.id, 'delete')}>Delete</button>
        </article>
      {/each}
      <section class="space-y-2"><h2 class="font-semibold">Schedules</h2><p>Not available yet.</p><button disabled class="rounded border px-3 py-1 opacity-50">Create schedule</button></section>
      <section class="space-y-2"><h2 class="font-semibold">Agent inbox</h2><p>Not available yet.</p><button disabled class="rounded border px-3 py-1 opacity-50">Open agent inbox</button></section>
    {/if}
  {/if}
</main>
