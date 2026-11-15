<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { page } from '$app/stores';
  import { goto } from '$app/navigation';
  import { mobile, showSidebar } from '$lib/stores';
  import SidebarIcon from '$lib/components/icons/Sidebar.svelte';
  import GlobeAlt from '$lib/components/icons/GlobeAlt.svelte';
  import Bell from '$lib/components/icons/Bell.svelte';
  import Bookmark from '$lib/components/icons/Bookmark.svelte';
  import Calendar from '$lib/components/icons/Calendar.svelte';
  import Sparkles from '$lib/components/icons/Sparkles.svelte';
  import Plus from '$lib/components/icons/Plus.svelte';
  import Spinner from '$lib/components/common/Spinner.svelte';
  import Markdown from '$lib/components/chat/Messages/Markdown.svelte';
  type Run = { id: string; state: { status: string; revision: number; artifact_id?: string | null; request: { brief: string }; instructions: string[] } };
  type Memory = { id: string; content: string; scope: string; confirmed: boolean; expires_at: string | null };
  type Schedule = { id: string; name: string; brief: string; interval_seconds: number; state: string; sync_state: string; last_error?: string | null; next_action_at?: string | null };
  type Capabilities = { research_mode: 'synthetic' | 'unverified'; schedules_enabled: boolean; discord_enabled: boolean };
  type InboxItem = { id: string; run_id: string; title: string; status: string; test_only: boolean; read_at?: string | null; dismissed_at?: string | null; created_at: string };
  let access = false, loading = true, error = '', brief = '', instruction = '', memoryText = '', scope = 'private';
  let runs: Run[] = [], memories: Memory[] = [], selected: Run | null = null;
  let schedules: Schedule[] = [], inbox: InboxItem[] = [];
  let assistantSection: 'inbox' | 'memories' | 'schedules' = 'inbox';
  $: unreadInbox = inbox.filter((item) => !item.read_at).length;
  let schedulesAvailable = true, inboxAvailable = true;
  let capabilities: Capabilities | null = null;
  let scheduleName = '', scheduleBrief = '', scheduleInterval = '86400', schedulePublic = false;
  let artifact: { content: unknown; test_only: boolean } | null = null;
  let controller: AbortController | null = null;
  let streamMessage = '';
  let busy = false;
  let mutationVersion = 0, refreshRequested = false, destroyed = false;
  let refreshTask: Promise<void> | null = null;
  let refreshTimer: ReturnType<typeof setInterval> | undefined;
  $: terminal = selected ? ['completed', 'failed', 'cancelled'].includes(selected.state.status) : true;
  $: canInstruct = !!selected && !terminal && selected.state.status !== 'cancelling';
  $: pane = $page.url.searchParams.get('pane') === 'assistant' ? 'assistant' : 'research';
  $: researchAvailable = capabilities?.research_mode === 'synthetic' || capabilities?.research_mode === 'unverified';
  $: schedulesEnabled = researchAvailable && capabilities?.schedules_enabled === true;
  const root = '/api/agent-platform-bridge';
  function intervalLabel(seconds: number): string {
    if (seconds % 86400 === 0) return `${seconds / 86400} ${seconds === 86400 ? 'day' : 'days'}`;
    if (seconds % 3600 === 0) return `${seconds / 3600} ${seconds === 3600 ? 'hour' : 'hours'}`;
    return `${Math.round(seconds / 60)} minutes`;
  }
  function localTime(value: string): string {
    const time = new Date(value);
    return Number.isNaN(time.getTime()) ? value : time.toLocaleString();
  }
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
    const res = await fetch(root + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(15000) });
    // A transport failure, 408, 429, or server error may have committed upstream.
    if (slot && (res.ok || (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429))) sessionStorage.removeItem(slot);
    if (!res.ok) throw new Error(`Request failed (${res.status})`);
    return res.status === 204 ? null : res.json();
  }
  function refresh(): Promise<void> {
    refreshRequested = true;
    if (refreshTask) return refreshTask;
    refreshTask = (async () => {
      while (refreshRequested && !destroyed) {
        refreshRequested = false;
        const version = mutationVersion;
        try {
          const [nextRuns, nextMemories] = await Promise.all([api('/runs'), api('/memories')]);
          const [scheduleResult, inboxResult, capabilitiesResult] = await Promise.allSettled([api('/schedules'), api('/inbox'), api('/capabilities')]);
          if (destroyed) return;
          if (version !== mutationVersion) { refreshRequested = true; continue; }
          runs = nextRuns; memories = nextMemories;
          capabilities = capabilitiesResult.status === 'fulfilled' && (capabilitiesResult.value?.research_mode === 'synthetic' || capabilitiesResult.value?.research_mode === 'unverified') && typeof capabilitiesResult.value?.schedules_enabled === 'boolean' ? capabilitiesResult.value : null;
          schedulesAvailable = scheduleResult.status === 'fulfilled';
          inboxAvailable = inboxResult.status === 'fulfilled';
          if (scheduleResult.status === 'fulfilled') schedules = scheduleResult.value;
          if (inboxResult.status === 'fulfilled') inbox = inboxResult.value.filter((item: InboxItem) => !item.dismissed_at);
          error = '';
        } catch (e) {
          if (destroyed) return;
          if (version !== mutationVersion) { refreshRequested = true; continue; }
          capabilities = null; error = e instanceof Error ? e.message : 'Agent platform unavailable';
        }
      }
    })().finally(() => { refreshTask = null; if (refreshRequested && !destroyed) void refresh(); });
    return refreshTask;
  }
  async function createRun() {
    if (busy || !researchAvailable) return; busy = true; mutationVersion += 1;
    try {
      selected = await api('/runs', 'POST', { kind: 'research', brief });
      brief = ''; await refresh(); if (selected) void watch(selected.id);
    } catch (e) { error = e instanceof Error ? e.message : 'Could not create run'; }
    finally { busy = false; }
  }
  async function command(type: string) {
    if (!selected || busy) return; busy = true; mutationVersion += 1;
    try {
      selected = await api(`/runs/${selected.id}/commands`, 'POST', type === 'instruct' ? { type, text: instruction } : { type });
      instruction = ''; await refresh();
    } catch (e) { error = e instanceof Error ? e.message : 'Command failed'; }
    finally { busy = false; }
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
    if (busy) return; busy = true; mutationVersion += 1;
    try { await api('/memories', 'POST', { content: memoryText, scope, provenance: { source: 'owner' } }); memoryText = ''; await refresh(); }
    catch (e) { error = e instanceof Error ? e.message : 'Could not save memory'; }
    finally { busy = false; }
  }
  async function memoryAction(id: string, action: string) {
    if (busy) return; busy = true; mutationVersion += 1;
    try { await api(`/memories/${id}${action === 'confirm' ? '/confirm' : ''}`, action === 'confirm' ? 'POST' : 'DELETE'); await refresh(); }
    catch (e) { error = e instanceof Error ? e.message : 'Memory action failed'; }
    finally { busy = false; }
  }
  async function createSchedule() {
    if (busy || !schedulesEnabled) return; busy = true; mutationVersion += 1;
    try {
      await api('/schedules', 'POST', { name: scheduleName, brief: scheduleBrief, interval_seconds: Number(scheduleInterval), public_brief: schedulePublic });
      scheduleName = ''; scheduleBrief = ''; schedulePublic = false; await refresh();
    } catch (e) { error = e instanceof Error && e.message.includes('(422)') ? 'Scheduled public research is not enabled or the brief is not eligible.' : e instanceof Error ? e.message : 'Could not create schedule'; }
    finally { busy = false; }
  }
  async function scheduleAction(id: string, action: 'pause' | 'resume' | 'delete' | 'run') {
    if (busy || ((action === 'run' || action === 'resume') && !schedulesEnabled)) return; busy = true; mutationVersion += 1;
    try {
      const result = await api(`/schedules/${id}${action === 'delete' ? '' : `/${action}`}`, action === 'delete' ? 'DELETE' : 'POST');
      await refresh();
      if (action === 'run' && result) { await goto('/agent-platform?pane=research'); await selectRun(result); }
    } catch (e) { error = e instanceof Error && e.message.includes('(422)') ? 'Scheduled public research is not enabled.' : e instanceof Error ? e.message : 'Schedule action failed'; }
    finally { busy = false; }
  }
  async function inboxAction(item: InboxItem, action: 'read' | 'dismiss' | 'open') {
    if (busy) return; busy = true; mutationVersion += 1;
    try {
      await api(`/inbox/${item.id}/${action === 'open' ? 'read' : action}`, 'POST');
      await refresh();
      if (action === 'open') { const run = await api(`/runs/${item.run_id}`); await goto('/agent-platform?pane=research'); await selectRun(run); }
    } catch (e) { error = e instanceof Error ? e.message : 'Inbox action failed'; }
    finally { busy = false; }
  }
  onMount(() => {
    refreshTimer = setInterval(() => {
      if (access && pane === 'assistant' && document.visibilityState === 'visible' && !busy) void refresh();
    }, 10000);
    void (async () => {
      try { await api('/access'); if (!destroyed) { access = true; await refresh(); } }
      catch { if (!destroyed) error = 'Access denied or agent platform unavailable.'; }
      if (!destroyed) loading = false;
    })();
  });
  onDestroy(() => { destroyed = true; if (refreshTimer) clearInterval(refreshTimer); controller?.abort(); });
</script>
<svelte:head><title>{pane === 'research' ? 'Research' : 'Assistant'} · Agent platform</title></svelte:head>
<div
  data-agent-shell
  class="flex h-screen max-h-[100dvh] w-full max-w-full flex-col transition-[max-width] duration-200 ease-in-out {$showSidebar ? 'md:max-w-[calc(100%-var(--sidebar-width))]' : ''}"
>
  <header class="flex h-12 shrink-0 items-center gap-2 border-b border-gray-100 px-3 dark:border-gray-850 md:px-4">
    {#if $mobile}
      <button type="button" id="sidebar-toggle-button" aria-label={$showSidebar ? 'Close Sidebar' : 'Open Sidebar'} class="flex size-8 shrink-0 items-center justify-center rounded-lg text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800" on:click={() => showSidebar.set(!$showSidebar)}>
        <SidebarIcon className="size-4" />
      </button>
    {/if}
    <span class="text-sm font-medium text-gray-700 dark:text-gray-200">{pane === 'research' ? 'Research' : 'Assistant'}</span>
    <span class="rounded-md bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-gray-500 dark:bg-gray-800 dark:text-gray-400">Preview</span>
  </header>
  <main data-agent-content class="min-h-0 flex-1 overflow-y-auto overscroll-contain">
    <div class="mx-auto w-full max-w-5xl px-4 pb-12 pt-7 sm:px-6 md:px-8 md:pt-10">
      <div class="mb-7 flex items-start gap-3">
        <div class="flex size-10 shrink-0 items-center justify-center rounded-2xl bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-200">
          {#if pane === 'research'}<GlobeAlt className="size-5" />{:else}<Sparkles className="size-5" />{/if}
        </div>
        <div class="min-w-0">
          <h1 class="text-xl font-semibold tracking-tight text-gray-900 dark:text-white sm:text-2xl">{pane === 'research' ? 'Research' : 'Assistant'}</h1>
          <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">{pane === 'research' ? 'Start a research run and follow its progress.' : 'Updates and settings for your ongoing work.'}</p>
        </div>
      </div>
      <p role="status" class="mb-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm leading-5 text-amber-950 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
        {#if capabilities?.research_mode === 'synthetic'}
          Owner preview: research replies are synthetic test fixtures; no model or tools run. Memory controls are live.
        {:else if capabilities?.research_mode === 'unverified'}
          Owner preview: research replies are model-generated and unverified. Check sources and findings before relying on them. Memory controls are live.
        {:else}
          Owner preview: research mode is unavailable. New research and schedule runs are disabled until its status can be checked.
        {/if}
      </p>
      {#if loading}
        <div class="flex min-h-48 items-center justify-center"><Spinner className="size-5" /><span class="sr-only">Loading…</span></div>
      {:else if !access}
        <p role="alert" class="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{error}</p>
      {:else}
        {#if error}<p role="alert" class="mb-5 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{error}</p>{/if}
        {#if pane === 'research'}
          <div class="grid min-w-0 gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(15rem,0.8fr)] lg:items-start">
            <div class="min-w-0 space-y-6">
              <form class="rounded-2xl border border-gray-100 bg-white p-4 shadow-sm dark:border-gray-800 dark:bg-gray-900 sm:p-5" on:submit|preventDefault={createRun}>
                <div class="mb-3"><label for="brief" class="text-sm font-semibold text-gray-900 dark:text-gray-100">Research brief</label><p class="mt-1 text-xs leading-5 text-gray-500 dark:text-gray-400">Describe what you would like to investigate.</p></div>
                <textarea id="brief" bind:value={brief} required maxlength="16000" rows="4" placeholder="What would you like to research?" class="w-full resize-y rounded-xl border border-gray-200 bg-gray-50/60 px-3 py-2.5 text-sm text-gray-900 outline-none placeholder:text-gray-400 focus:border-gray-400 dark:border-gray-700 dark:bg-gray-850 dark:text-gray-100 dark:focus:border-gray-500"></textarea>
                <div class="mt-3 flex justify-end"><button disabled={busy || !researchAvailable || !brief.trim()} class="inline-flex items-center gap-1.5 rounded-xl bg-gray-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-gray-700 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white" type="submit"><Plus className="size-4" />Start research</button></div>
              </form>
              {#if selected}
                <section class="min-w-0 space-y-4 rounded-2xl border border-gray-100 bg-white p-4 shadow-sm dark:border-gray-800 dark:bg-gray-900 sm:p-5">
                  <div class="min-w-0"><p class="mb-1 text-xs font-medium uppercase tracking-wide text-gray-400">Selected run</p><h2 class="break-words text-base font-semibold text-gray-900 dark:text-gray-100">{selected.state.request.brief}</h2><p class="mt-1 text-xs text-gray-500 dark:text-gray-400">Status: {selected.state.status} · Revision: {selected.state.revision}</p><p class="mt-1 text-xs text-gray-400" aria-live="polite">{streamMessage}</p></div>
                  {#if artifact}
                    <section class="space-y-2 rounded-xl bg-gray-50 p-4 dark:bg-gray-850" aria-label="Report">
                      <h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">Report <span class="ml-1 rounded-md bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">{artifact.test_only ? 'Test only' : 'Unverified'}</span></h3>
                      <div class="prose prose-sm max-w-none break-words text-gray-700 dark:prose-invert dark:text-gray-200"><Markdown id="agent-report-{selected.id}" content={reportText(artifact.content)} allowHtml={false} allowRemoteContent={false} allowEmbeds={false} editCodeBlock={false} /></div>
                    </section>
                  {/if}
                  <div class="space-y-2"><h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">Instructions</h3>{#each selected.state.instructions as item}<p class="whitespace-pre-wrap break-words text-sm leading-6 text-gray-600 dark:text-gray-300">{item}</p>{/each}</div>
                  <form on:submit|preventDefault={() => command('instruct')} class="space-y-2">
                    <label for="instruction" class="block text-sm font-medium">Add instruction</label>
                    <textarea id="instruction" bind:value={instruction} required disabled={!canInstruct || busy} rows="2" class="w-full rounded-xl border border-gray-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-gray-400 disabled:opacity-50 dark:border-gray-700"></textarea>
                    <button disabled={!canInstruct || busy || !instruction.trim()} class="rounded-xl border border-gray-200 px-3 py-1.5 text-sm font-medium hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800" type="submit">Send instruction</button>
                  </form>
                  <div class="flex flex-wrap gap-2">
                    <button disabled={busy || !['queued','running'].includes(selected.state.status)} class="rounded-xl border border-gray-200 px-3 py-1.5 text-sm hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800" on:click={() => command('pause')}>Pause</button>
                    <button disabled={busy || selected.state.status !== 'paused'} class="rounded-xl border border-gray-200 px-3 py-1.5 text-sm hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800" on:click={() => command('resume')}>Resume</button>
                    <button disabled={busy || terminal || selected.state.status === 'cancelling'} class="rounded-xl border border-gray-200 px-3 py-1.5 text-sm hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-gray-700 dark:hover:bg-gray-800" on:click={() => command('cancel')}>Cancel run</button>
                  </div>
                </section>
              {/if}
            </div>
            <section class="min-w-0 rounded-2xl border border-gray-100 bg-white p-4 dark:border-gray-800 dark:bg-gray-900 sm:p-5">
              <div class="mb-3 flex items-center justify-between"><h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">Runs</h2><span class="text-xs text-gray-400">{runs.length}</span></div>
              {#if runs.length === 0}<p class="py-5 text-center text-sm text-gray-400">No runs yet.</p>{/if}
              <div class="space-y-1">
                {#each runs as run (run.id)}
                  <button aria-pressed={selected?.id === run.id} class="block w-full min-w-0 rounded-xl px-3 py-2.5 text-left transition {selected?.id === run.id ? 'bg-gray-100 dark:bg-gray-800' : 'hover:bg-gray-50 dark:hover:bg-gray-850'}" on:click={() => selectRun(run)}><span class="block truncate text-sm font-medium text-gray-800 dark:text-gray-200">{run.state.request.brief}</span><span class="mt-1 block text-xs capitalize text-gray-500">{run.state.status}</span></button>
                {/each}
              </div>
            </section>
          </div>
        {:else}
          <section class="mx-auto w-full max-w-3xl" aria-label="Assistant workspace">
            <nav aria-label="Assistant sections" class="flex gap-1 overflow-x-auto border-b border-gray-100 dark:border-gray-800">
              <button type="button" aria-pressed={assistantSection === 'inbox'} on:click={() => assistantSection = 'inbox'} class="flex shrink-0 items-center gap-1.5 border-b-2 px-3 pb-3 pt-1 text-sm font-medium transition {assistantSection === 'inbox' ? 'border-gray-800 text-gray-900 dark:border-gray-100 dark:text-white' : 'border-transparent text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'}"><Bell className="size-4" />Inbox{#if unreadInbox}<span class="rounded-full bg-gray-100 px-1.5 text-xs text-gray-600 dark:bg-gray-800 dark:text-gray-300">{unreadInbox}</span>{/if}</button>
              <button type="button" aria-pressed={assistantSection === 'memories'} on:click={() => assistantSection = 'memories'} class="flex shrink-0 items-center gap-1.5 border-b-2 px-3 pb-3 pt-1 text-sm font-medium transition {assistantSection === 'memories' ? 'border-gray-800 text-gray-900 dark:border-gray-100 dark:text-white' : 'border-transparent text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'}"><Bookmark className="size-4" />Memories</button>
              <button type="button" aria-pressed={assistantSection === 'schedules'} on:click={() => assistantSection = 'schedules'} class="flex shrink-0 items-center gap-1.5 border-b-2 px-3 pb-3 pt-1 text-sm font-medium transition {assistantSection === 'schedules' ? 'border-gray-800 text-gray-900 dark:border-gray-100 dark:text-white' : 'border-transparent text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200'}"><Calendar className="size-4" />Schedules</button>
            </nav>
            {#if assistantSection === 'inbox'}
              <section aria-label="Agent inbox" class="pt-7">
                <h2 class="text-base font-semibold text-gray-900 dark:text-gray-100">Your briefing</h2>
                <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">Updates from your scheduled research appear here.</p>
                {#if !inboxAvailable}
                  <p role="status" class="py-12 text-center text-sm text-gray-500">Inbox is temporarily unavailable.</p>
                {:else if inbox.length === 0}
                  <div class="flex flex-col items-center py-16 text-center"><Bell className="size-6 text-gray-300 dark:text-gray-600" /><p class="mt-3 text-sm font-medium text-gray-600 dark:text-gray-300">All caught up</p><p class="mt-1 text-xs text-gray-400">There are no updates yet.</p></div>
                {:else}
                  <div class="mt-5 divide-y divide-gray-100 dark:divide-gray-800">
                    {#each inbox as item (item.id)}
                      <article class="flex min-w-0 items-start gap-3 py-4">
                        <span class="mt-1 flex size-7 shrink-0 items-center justify-center text-gray-400"><Bell className="size-4" /></span>
                        <div class="min-w-0 flex-1"><p class="break-words text-sm font-medium text-gray-800 dark:text-gray-200">{item.title}</p><p class="mt-1 text-xs capitalize text-gray-500">{item.status}{item.test_only ? ' · Test only' : ''}{item.read_at ? '' : ' · Unread'}</p><div class="mt-2 flex flex-wrap gap-x-4 gap-y-1"><button disabled={busy} on:click={() => inboxAction(item, 'open')} class="text-xs font-medium text-gray-700 hover:underline disabled:opacity-40 dark:text-gray-300">View run</button>{#if !item.read_at}<button disabled={busy} on:click={() => inboxAction(item, 'read')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Mark read</button>{/if}<button disabled={busy} on:click={() => inboxAction(item, 'dismiss')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Dismiss</button></div></div>
                      </article>
                    {/each}
                  </div>
                {/if}
              </section>
            {:else if assistantSection === 'memories'}
              <section aria-label="Memories" class="pt-7">
                <h2 class="text-base font-semibold text-gray-900 dark:text-gray-100">Memories</h2>
                <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">Context your assistant can remember. Unconfirmed memories expire after 30 days.</p>
                <form class="mt-6 space-y-3" on:submit|preventDefault={saveMemory}>
                  <label for="memory" class="block text-sm font-medium">Remember</label>
                  <textarea id="memory" bind:value={memoryText} required maxlength="4000" rows="3" placeholder="Add something to remember" class="w-full rounded-xl border border-gray-200 bg-transparent px-3 py-2.5 text-sm outline-none placeholder:text-gray-400 focus:border-gray-400 dark:border-gray-700"></textarea>
                  <div class="flex flex-wrap items-center gap-2"><label for="scope" class="text-xs text-gray-500">Scope</label><select id="scope" bind:value={scope} class="rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-sm dark:border-gray-700"><option value="private">Private</option><option value="public">Public</option></select><button disabled={busy || !memoryText.trim()} class="ml-auto rounded-xl bg-gray-900 px-4 py-2 text-sm font-medium text-white hover:bg-gray-700 disabled:cursor-not-allowed disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white" type="submit">Save memory</button></div>
                </form>
                <div class="mt-5 divide-y divide-gray-100 border-t border-gray-100 dark:divide-gray-800 dark:border-gray-800">
                  {#if memories.length === 0}<p class="py-10 text-center text-sm text-gray-400">No memories yet.</p>{/if}
                  {#each memories as memory (memory.id)}
                    <article class="space-y-2 py-4"><p class="whitespace-pre-wrap break-words text-sm leading-6 text-gray-800 dark:text-gray-200">{memory.content}</p><p class="text-xs text-gray-500">{memory.scope} · {memory.confirmed ? 'Confirmed' : `Expires ${memory.expires_at}`}</p><div class="flex gap-4">{#if !memory.confirmed}<button disabled={busy} class="text-xs font-medium text-gray-700 hover:underline disabled:opacity-40 dark:text-gray-300" on:click={() => memoryAction(memory.id, 'confirm')}>Confirm</button>{/if}<button disabled={busy} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200" on:click={() => memoryAction(memory.id, 'delete')}>Delete</button></div></article>
                  {/each}
                </div>
              </section>
            {:else}
              <section aria-label="Schedules" class="pt-7">
                <h2 class="text-base font-semibold text-gray-900 dark:text-gray-100">Schedules</h2>
                <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">Run research on a recurring interval. Deleting a schedule does not cancel an existing run.</p>
                {#if !schedulesAvailable}<p role="status" class="mt-4 text-sm text-gray-500">Schedules are temporarily unavailable.</p>{:else}
                  {#if !schedulesEnabled}<p role="status" class="mt-4 text-xs leading-5 text-gray-500 dark:text-gray-400">New schedules and runs are disabled until public research is enabled.</p>{/if}
                  <form class="mt-6 space-y-3" on:submit|preventDefault={createSchedule}>
                    <label for="schedule-name" class="block text-sm font-medium">Name</label><input id="schedule-name" bind:value={scheduleName} required maxlength="100" class="w-full rounded-xl border border-gray-200 bg-transparent px-3 py-2.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700" placeholder="Daily briefing" />
                    <label for="schedule-brief" class="block text-sm font-medium">Research brief</label><textarea id="schedule-brief" bind:value={scheduleBrief} required maxlength="16000" rows="3" class="w-full rounded-xl border border-gray-200 bg-transparent px-3 py-2.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700" placeholder="What should be researched?"></textarea>
                    <label class="flex items-start gap-2 text-xs leading-5 text-gray-500 dark:text-gray-400"><input type="checkbox" bind:checked={schedulePublic} required class="mt-1 shrink-0" /><span>I confirm this brief contains no private information. Only this brief is sent to public-research agents; private memories, chats, and cluster context are excluded. Agents may use public read tools only.</span></label>
                    <div class="flex flex-wrap items-center gap-2"><label for="schedule-interval" class="text-xs text-gray-500">Every</label><select id="schedule-interval" bind:value={scheduleInterval} class="rounded-lg border border-gray-200 bg-transparent px-2 py-1.5 text-sm dark:border-gray-700"><option value="900">15 minutes</option><option value="1800">30 minutes</option><option value="3600">Hour</option><option value="21600">6 hours</option><option value="43200">12 hours</option><option value="86400">Day</option><option value="604800">Week</option><option value="2678400">31 days</option></select><button disabled={busy || !schedulesEnabled || !scheduleName.trim() || !scheduleBrief.trim() || !schedulePublic} type="submit" class="ml-auto rounded-xl bg-gray-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900">Create schedule</button></div>
                  </form>
                  {#if schedules.length === 0}<p class="py-10 text-center text-sm text-gray-400">No schedules yet.</p>{/if}
                  <div class="mt-5 divide-y divide-gray-100 border-t border-gray-100 dark:divide-gray-800 dark:border-gray-800">
                    {#each schedules.filter((schedule) => schedule.state !== 'deleted') as schedule (schedule.id)}
                      <article class="py-4"><p class="break-words text-sm font-medium">{schedule.name}</p><p class="mt-1 text-xs text-gray-500">Every {intervalLabel(schedule.interval_seconds)} · {schedule.state} · sync {schedule.sync_state}</p>{#if schedule.next_action_at}<p class="mt-1 text-xs text-gray-500">Next: {localTime(schedule.next_action_at)}</p>{/if}{#if schedule.last_error}<p class="mt-1 break-words text-xs text-red-600 dark:text-red-300">{schedule.last_error}</p>{/if}<div class="mt-2 flex flex-wrap gap-x-4 gap-y-1"><button disabled={busy || !schedulesEnabled || schedule.state !== 'active'} on:click={() => scheduleAction(schedule.id, 'run')} class="text-xs font-medium text-gray-700 hover:underline disabled:opacity-40 dark:text-gray-300">Run now</button>{#if schedule.state === 'active'}<button disabled={busy} on:click={() => scheduleAction(schedule.id, 'pause')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Pause</button>{:else if schedule.state === 'paused'}<button disabled={busy || !schedulesEnabled} on:click={() => scheduleAction(schedule.id, 'resume')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Resume</button>{/if}<button disabled={busy} on:click={() => scheduleAction(schedule.id, 'delete')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Delete</button></div></article>
                    {/each}
                  </div>
                {/if}
              </section>
            {/if}
          </section>
        {/if}
      {/if}
    </div>
  </main>
</div>
