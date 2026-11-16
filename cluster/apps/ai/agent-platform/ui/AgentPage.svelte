<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { page } from '$app/stores';
  import { goto } from '$app/navigation';
  import { mobile, showSidebar, models, settings, config } from '$lib/stores';
  import { generateTitle } from '$lib/apis';
  import { resolveDefaultModelIds } from '$lib/utils';
  import MessageComposerShell from '$lib/components/common/MessageComposerShell.svelte';
  import SidebarIcon from '$lib/components/icons/Sidebar.svelte';
  import GlobeAlt from '$lib/components/icons/GlobeAlt.svelte';
  import Bell from '$lib/components/icons/Bell.svelte';
  import Bookmark from '$lib/components/icons/Bookmark.svelte';
  import Calendar from '$lib/components/icons/Calendar.svelte';
  import Sparkles from '$lib/components/icons/Sparkles.svelte';
  import Plus from '$lib/components/icons/Plus.svelte';
  import Spinner from '$lib/components/common/Spinner.svelte';
  import Markdown from '$lib/components/chat/Messages/Markdown.svelte';
  type Run = { id: string; title: string | null; awaiting_input?: boolean; state: { status: string; revision: number; artifact_id?: string | null; request: { brief: string; profile?: { fanout: number; budget_seconds: number; review_cycles: number } }; instructions: string[] } };
  type ArtifactSummary = { provisional?: boolean | null; id: string; revision: number; kind: string; created_at: string; partial: boolean; gaps: string[] };
  type Artifact = { provisional?: boolean | null; id: string; run_id: string; revision: number; kind: string; content: unknown; test_only: boolean };
  type TaskCounts = { planned: number; active: number; completed: number };
  type Clarification = { id: string; revision: number; questions: string[]; created_at: string; answer?: string | null; answered_at?: string | null };
  type PlanStep = { stage: 'planning' | 'scope_review' | 'plan_correction'; attempt: number; status: string; created_at: string | null; started_at: string | null; updated_at: string; parent_started_at: string };
  type RequirementCoverage = { requirement_id: string; status: 'answered' | 'partial' | 'unanswered' | 'blocked_by_owner'; evidence_claim_ids: string[]; explanation: string };
  type Evidence = { usage?: {settled_turns: number; provider_reported: {prompt_tokens: number; output_tokens: number; total_tokens: number} | null; budget_charge_tokens: number; turns_reserved: number; searches_used: number} | null; protocol: string; provenance_only: boolean; counts: {copied_passages: number; source_urls: number; checkpoints: number; claims_with_quote_links: number} | null; latest_snapshot: {id: string; digest: string; sealed: boolean; gaps: string[] | null} | null; coverage: {assessment: string; requirements: {id: string; question: string; priority: string; planned_packets: number; checkpoints: number}[]; unknowns: {id: string; description: string; blocks: string[]}[]} | null; review: {coverage?: RequirementCoverage[] | null; action: string | null; approved: boolean; draft_id: string | null; issues: {id: string; kind: string; severity: string; description: string; acceptance: string}[]} | null };
  type Progress = { evidence?: Evidence; stop_reason?: string | null; current_step?: PlanStep | null; clock_started?: boolean; research_started_at?: string | null; awaiting_input?: boolean; counts_by_type?: { research: TaskCounts; edit: TaskCounts }; max_concurrency?: number; wrapping_up?: boolean; latest_artifact?: {provisional?: boolean | null; id: string; kind: string; partial: boolean; gaps: string[]} | null; run_id: string; revision: number; status: string; phase: string | null; cycle: number | null; started_at: string; updated_at: string; counts: { planned: number; active: number; completed: number }; tasks: { label: string; status: string; type?: 'research' | 'edit'; packet_id?: string | null; slice?: number | null; slice_state?: string | null; stop_reason?: string | null; next_action?: string | null }[] };
  type Memory = { id: string; content: string; scope: string; confirmed: boolean; expires_at: string | null };
  type Schedule = { id: string; name: string; brief: string; interval_seconds: number; state: string; sync_state: string; last_error?: string | null; next_action_at?: string | null };
  type Capabilities = { research_mode: 'synthetic' | 'unverified'; schedules_enabled: boolean; discord_enabled: boolean };
  type InboxItem = { reason?: string | null; clarification?: Clarification | null; id: string; run_id: string; title: string; status: string; test_only: boolean; read_at?: string | null; dismissed_at?: string | null; created_at: string };
  let clarification: Clarification | null = null, clarificationUnavailable = false;
  let clarifications: Clarification[] = [], clarificationRequest = 0;
  let memoryQuery = '', memoryResults: Memory[] = [], memorySelected = new Set<string>(), memorySearchBusy = false, memoryNotice = '';
  let access = false, loading = true, error = '', brief = '', instruction = '', memoryText = '', scope = 'private';
  let runs: Run[] = [], memories: Memory[] = [], selected: Run | null = null;
  let schedules: Schedule[] = [], inbox: InboxItem[] = [];
  let assistantSection: 'inbox' | 'memories' | 'schedules' = 'inbox';
  $: unreadInbox = inbox.filter((item) => !item.read_at).length;
  let schedulesAvailable = true, inboxAvailable = true;
  let capabilities: Capabilities | null = null;
  let scheduleName = '', scheduleBrief = '', scheduleInterval = '86400', schedulePublic = false;
  let artifact: Artifact | null = null;
  let maxConcurrency = 4, draftsOpen = false, draftsLoading = false, draftError = '';
  let drafts: ArtifactSummary[] = [], draftArtifact: Artifact | null = null, draftRequest = 0;
  let controller: AbortController | null = null;
  let streamMessage = '';
  let progress: Progress | null = null, progressUnavailable = false, sessionsOpen = false;
  let progressTask: Promise<void> | null = null;
  let clockNow = Date.now();
  let expandedMessages = new Set<number>();
  const titleAttempts = new Set<string>();
  let busy = false;
  let mutationVersion = 0, refreshRequested = false, destroyed = false;
  let refreshTask: Promise<void> | null = null;
  let refreshTimer: ReturnType<typeof setInterval> | undefined;
  $: terminal = selected ? ['completed', 'failed', 'cancelled'].includes(selected.state.status) : true;
  $: awaitingInput = !terminal && selected?.state.status !== 'cancelling' && (selected?.awaiting_input === true || (progress?.revision === selected?.state.revision && progress?.awaiting_input === true) || (clarification?.revision === selected?.state.revision && clarification?.answered_at == null));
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
  function phaseLabel(phase: string): string {
    const labels: Record<string, string> = { clarify: 'A few details before research', plan: 'Planning research', research: 'Investigating sources', extract: 'Extracting evidence', snapshot: 'Saving evidence snapshot', finalize: 'Collecting research findings', edit: 'Editing report', assemble: 'Assembling revisions', draft: 'Writing report', review: 'Reviewing report', publish: 'Preparing report', cancel: 'Cancelling research' };
    return labels[phase.toLowerCase()] ?? phase.replace(/_/g, ' ');
  }
  function currentPhaseLabel(value: Progress): string {
    if (value.phase === 'plan' && value.current_step) {
      const step = value.current_step;
      return step.stage === 'plan_correction' ? 'Correcting research plan' : step.stage === 'scope_review' ? step.attempt === 2 ? 'Checking corrected plan' : 'Checking plan scope' : 'Planning research';
    }
    return value.phase ? phaseLabel(value.phase) : 'Research in progress';
  }
  function stopReasonLabel(reason: string): string {
    const labels: Record<string, string> = {planning_budget_exhausted:'The planning time limit was reached before further work could be planned.',fallback_after_failure:'An approved partial report was kept after later work failed.',coverage_budget_exhausted:'Remaining coverage work did not fit the available investigation budget.',coverage_complete:'The reviewer marked the core questions answered. Source accuracy remains unverified.',search_budget_exhausted:'The search budget ended; remaining questions may be unanswered.',turn_budget_exhausted:'The investigator turn budget ended; remaining questions may be unanswered.',synthesis_reserve:'Research stopped to reserve time for synthesis and review.',blocked_by_owner:'Remaining work depends on an unresolved owner choice.',no_actionable_work:'No further actionable research was identified; check the reported coverage.',budget_exhausted:'Research budget ended. Saved drafts and evidence remain available.',review_unresolved:'Review left unresolved issues. Saved drafts were not approved for publication.',review_limit:'The review limit was reached without an approved final report.',invalid_agent_output:'An agent returned an invalid result.',invalid_activity_response:'An activity returned an invalid result.',evidence_context_limit:'The available evidence exceeded the current synthesis limit.',edit_conflict:'Report revisions could not be reconciled.',insufficient_evidence:'There was insufficient evidence for publication.',clarification_required:'This scheduled run needed owner input.',clarification_timeout:'The clarification wait ended without an answer.',remote_tasks_terminated:'Cancellation was confirmed by the remote agents.',missing_publication_commit:'Publication could not be confirmed.',execution_closed_or_missing:'The workflow execution could not be confirmed.'};
    return labels[reason] ?? reason.replace(/_/g,' ');
  }
  async function openProvisionalDraft() {
    const latest = progress?.latest_artifact;
    if (!latest || latest.kind !== 'draft' || latest.provisional !== true) return;
    if (!draftsOpen) await toggleDrafts();
    await viewDraft(latest.id);
  }
  function coverageStatusLabel(status: string): string {
    return ({answered:'Answered',partial:'Partially answered',unanswered:'Unanswered',blocked_by_owner:'Blocked by owner choice'} as Record<string,string>)[status] ?? 'Unknown';
  }
  function coverageQuestion(id: string): string {
    return progress?.evidence?.coverage?.requirements.find(item=>item.id===id)?.question ?? id.replace(/_/g,' ');
  }
  function toggleMessage(index: number) {
    const next = new Set(expandedMessages); if (next.has(index)) next.delete(index); else next.add(index); expandedMessages = next;
  }
  function elapsed(start: string, end: number): string {
    const seconds = Math.max(0, Math.floor((end - Date.parse(start)) / 1000));
    if (!Number.isFinite(seconds)) return '';
    return seconds >= 60 ? `${Math.floor(seconds / 60)}m ${seconds % 60}s` : `${seconds}s`;
  }
  function reportText(content: unknown): string {
    if (typeof content === 'string') return content;
    if (content && typeof content === 'object' && 'markdown' in content && typeof content.markdown === 'string') return content.markdown;
    return JSON.stringify(content, null, 2);
  }
  function partialReport(content: unknown): boolean {
    return !!content && typeof content === 'object' && 'partial' in content && content.partial === true;
  }
  function reportGaps(content: unknown): string[] {
    return content && typeof content === 'object' && 'gaps' in content && Array.isArray(content.gaps)
      ? content.gaps.filter((gap): gap is string => typeof gap === 'string') : [];
  }
  function resetDrafts() {
    draftRequest += 1; draftsOpen = false; draftsLoading = false; drafts = []; draftArtifact = null; draftError = '';
  }
  async function toggleDrafts() {
    if (!selected) return;
    if (draftsOpen) { resetDrafts(); return; }
    const runId = selected.id, requestId = ++draftRequest;
    draftsOpen = true; draftsLoading = true; draftError = '';
    try {
      const result: ArtifactSummary[] = await api(`/runs/${runId}/artifacts`);
      if (selected?.id === runId && requestId === draftRequest) drafts = result.filter(item => item.kind === 'draft').reverse();
    } catch { if (selected?.id === runId && requestId === draftRequest) draftError = 'Saved drafts are temporarily unavailable.'; }
    finally { if (requestId === draftRequest) draftsLoading = false; }
  }
  async function viewDraft(id: string) {
    if (!selected) return;
    const runId = selected.id, requestId = ++draftRequest;
    draftsLoading = true; draftError = '';
    try {
      const result: Artifact = await api(`/artifacts/${id}`);
      if (selected?.id === runId && requestId === draftRequest) {
        if (result.kind !== 'draft' || result.run_id !== runId) throw new Error('Invalid draft');
        draftArtifact = result;
      }
    } catch { if (selected?.id === runId && requestId === draftRequest) draftError = 'Could not read this saved draft.'; }
    finally { if (requestId === draftRequest) draftsLoading = false; }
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
          const refreshed = nextRuns.find((run: Run) => run.id === selected?.id);
          if (refreshed && selected) selected = { ...selected, title: refreshed.title, awaiting_input: refreshed.awaiting_input };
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
  function runTitle(run: Run): string {
    if (run.title) return run.title;
    const words = run.state.request.brief.trim().replace(/\s+/g, ' ');
    const characters = Array.from(words);
    return characters.length > 56 ? characters.slice(0, 55).join('').trimEnd() + '…' : words || 'Untitled research';
  }
  async function titleRun(run: Run) {
    if (run.title || run.awaiting_input || titleAttempts.has(run.id)) return;
    titleAttempts.add(run.id);
    let title = runTitle(run);
    const model = resolveDefaultModelIds($models, $settings?.models, $config?.default_models?.split(','))[0];
    if (model && ($settings?.title?.auto ?? true)) {
      try {
        const generated = await Promise.race([
          generateTitle(localStorage.token || '', model, [{ role: 'user', content: run.state.request.brief }]),
          new Promise<null>((resolve) => setTimeout(() => resolve(null), 15000))
        ]);
        if (typeof generated === 'string' && generated.trim()) title = Array.from(generated.trim().replace(/\s+/g, ' ')).slice(0, 80).join('');
      } catch { /* Retain the short brief as a useful fallback. */ }
    }
    if (destroyed) return;
    try {
      mutationVersion += 1;
      const updated: Run = await api(`/runs/${run.id}/title`, 'POST', { title });
      runs = runs.map((item) => item.id === run.id ? { ...item, title: updated.title } : item);
      if (selected?.id === run.id) selected = { ...selected, title: updated.title };
    } catch { void refresh(); } // Another tab may have already set the title.
  }
  function refreshProgress(id: string): Promise<void> {
    if (progressTask) return progressTask;
    progressTask = (async () => {
      try {
        const next: Progress = await api(`/runs/${id}/progress`);
        if (!destroyed && selected?.id === id && selected.state.revision === next.revision) {
          progress = next; progressUnavailable = false;
          selected = { ...selected, awaiting_input: next.awaiting_input === true };
          runs = runs.map(run => run.id === id ? {...run, awaiting_input: next.awaiting_input === true} : run);
          await loadClarifications(id);
        }
      } catch { if (!destroyed && selected?.id === id) progressUnavailable = true; }
    })().finally(() => { progressTask = null; if (!destroyed && selected && selected.id !== id) void refreshProgress(selected.id); });
    return progressTask;
  }
  async function loadClarifications(id: string) {
    const requestId = ++clarificationRequest;
    try {
      const history: Clarification[] = await api(`/runs/${id}/clarifications`);
      if (!destroyed && selected?.id === id && requestId === clarificationRequest) {
        clarifications = history;
        clarification = history.find(item => item.revision === selected?.state.revision && item.answered_at == null) ?? null;
        clarificationUnavailable = false;
      }
    } catch { if (selected?.id === id && requestId === clarificationRequest) clarificationUnavailable = true; }
  }
  function resetClarifications() { clarificationRequest += 1; clarifications = []; clarification = null; clarificationUnavailable = false; }
  function toggleSessions() { sessionsOpen = !sessionsOpen; if (sessionsOpen) void refresh(); }
  function newRun() {
    controller?.abort(); resetDrafts(); resetClarifications(); maxConcurrency = 4; selected = null; expandedMessages = new Set(); progress = null; artifact = null; streamMessage = ''; instruction = ''; sessionsOpen = false;
  }
  function composerKey(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (selected ? canInstruct && instruction.trim() : researchAvailable && brief.trim()) void (selected ? sendInstruction() : createRun());
    }
  }
  async function createRun() {
    if (busy || !researchAvailable) return; busy = true; mutationVersion += 1;
    try {
      selected = await api('/runs', 'POST', { kind: 'research', brief, incremental: true, profile: { fanout: Number(maxConcurrency), budget_seconds: 7200, review_cycles: 3 } });
      brief = ''; await refresh(); if (selected) { void titleRun(selected); void refreshProgress(selected.id); void watch(selected.id); }
    } catch (e) { error = e instanceof Error ? e.message : 'Could not create run'; }
    finally { busy = false; }
  }
  async function sendInstruction() {
    if (!selected || busy || !instruction.trim()) return;
    if (!awaitingInput) { await command('instruct'); return; }
    if (!clarification || clarification.revision !== selected.state.revision) {
      error = 'The questions changed. Refresh this session before answering.'; return;
    }
    const runId = selected.id, questionId = clarification.id;
    busy = true; mutationVersion += 1;
    try {
      const updated: Run = await api(`/runs/${runId}/clarification/${questionId}`, 'POST', {answer: instruction});
      if (selected?.id === runId) {
        selected = updated; progress = null; instruction = ''; clarification = null; clarificationUnavailable = false;
        await refresh(); void refreshProgress(runId);
      }
    } catch (e) {
      error = e instanceof Error && e.message.includes('(409)') ? 'This question was already answered or the brief changed. Refresh the session before trying again.' : 'Could not submit the answer. Your text is kept here.';
      void refreshProgress(runId);
    } finally { busy = false; }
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
  async function selectRun(run: Run) { resetDrafts(); resetClarifications(); instruction = ''; selected = run; expandedMessages = new Set(); progress = null; sessionsOpen = false; void titleRun(run); void refreshProgress(run.id); await loadArtifact(run); if (selected?.id === run.id) void watch(run.id); }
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
                if (!current.signal.aborted && selected?.id === id) { selected = updated; await loadArtifact(updated); void refreshProgress(id); await refresh(); }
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
  async function searchMemories() {
    if (memorySearchBusy || !memoryQuery.trim()) return;
    memorySearchBusy = true; memoryNotice = ''; memorySelected = new Set();
    try { memoryResults = await api(`/memories/search?q=${encodeURIComponent(memoryQuery)}`); if (!memoryResults.length) memoryNotice = 'No confirmed memories match this search.'; }
    catch { memoryResults = []; memoryNotice = 'Could not search saved memories.'; }
    finally { memorySearchBusy = false; }
  }
  function selectMemory(id: string, checked: boolean) {
    const next = new Set(memorySelected); checked ? next.add(id) : next.delete(id); memorySelected = next;
  }
  async function copyMemoryContext() {
    const text = memoryResults.filter(item => memorySelected.has(item.id)).map(item => item.content).join('\n\n');
    if (!text) return;
    try { await navigator.clipboard.writeText(text); memoryNotice = 'Selected context copied. Nothing was sent to a research run.'; }
    catch { memoryNotice = 'Clipboard is unavailable. Select and copy the context below.'; }
  }
  async function saveMemory() {
    if (busy) return; busy = true; mutationVersion += 1;
    try { await api('/memories', 'POST', { content: memoryText, scope, provenance: { source: 'owner' } }); memoryText = ''; await refresh(); }
    catch (e) { error = e instanceof Error ? e.message : 'Could not save memory'; }
    finally { busy = false; }
  }
  async function memoryAction(id: string, action: string) {
    if (busy) return; busy = true; mutationVersion += 1;
    try { await api(`/memories/${id}${action === 'confirm' ? '/confirm' : ''}`, action === 'confirm' ? 'POST' : 'DELETE'); if (action === 'delete') { memoryResults = memoryResults.filter(item => item.id !== id); const next = new Set(memorySelected); next.delete(id); memorySelected = next; } await refresh(); }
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
      clockNow = Date.now();
      if (access && document.visibilityState === 'visible' && !busy) {
        if (pane === 'assistant') void refresh();
        else if (selected && !terminal) void refreshProgress(selected.id);
      }
    }, 10000);
    void (async () => {
      try { await api('/access'); if (!destroyed) { access = true; await refresh(); } }
      catch { if (!destroyed) error = 'Access denied or agent platform unavailable.'; }
      if (!destroyed) loading = false;
    })();
  });
  onDestroy(() => { destroyed = true; if (refreshTimer) clearInterval(refreshTimer); controller?.abort(); });
</script>
<svelte:window on:keydown={(event) => { if (event.key === 'Escape') sessionsOpen = false; }} />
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
    <span class="max-w-[40vw] truncate text-sm font-medium text-gray-700 dark:text-gray-200">{pane === 'research' ? (selected?.title && selected.title !== selected.state.request.brief ? selected.title : 'Research') : 'Assistant'}</span>
    {#if pane === 'research' && access}
      <div class="relative ml-auto">
        <button type="button" aria-expanded={sessionsOpen} aria-label="Research sessions" class="rounded-lg px-3 py-1.5 text-sm text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800" on:click={toggleSessions}>Sessions <span aria-hidden="true">⌄</span></button>
        {#if sessionsOpen}
          <div class="absolute right-0 top-full z-30 mt-1 w-72 max-w-[calc(100vw-2rem)] rounded-xl border border-gray-100 bg-white p-2 shadow-lg dark:border-gray-700 dark:bg-gray-900" role="region" aria-label="Recent research sessions">
            <p class="px-2 py-1.5 text-xs font-medium text-gray-500">Recent research</p>
            <div class="max-h-72 overflow-y-auto">
              {#if !runs.length}<p class="px-2 py-3 text-sm text-gray-400">No sessions yet.</p>{/if}
              {#each runs as run (run.id)}
                <button type="button" class="block w-full rounded-lg px-2 py-2 text-left hover:bg-gray-50 dark:hover:bg-gray-800" on:click={() => selectRun(run)}><span class="block truncate text-sm">{runTitle(run)}</span><span class="text-xs capitalize text-gray-500">{run.awaiting_input && !['completed','failed','cancelled','cancelling'].includes(run.state.status) ? 'Needs input' : run.state.status}</span></button>
              {/each}
            </div>
          </div>
        {/if}
      </div>
      <button type="button" aria-label="New research" title="New research" on:click={newRun} class="rounded-lg p-2 text-gray-600 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-gray-800"><Plus className="size-4" /></button>
    {/if}
    <span class="rounded-md bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-gray-500 dark:bg-gray-800 dark:text-gray-400">Preview</span>
  </header>
  <main data-agent-content class="min-h-0 flex-1 overflow-y-auto overscroll-contain">
    <div class="mx-auto w-full max-w-5xl px-4 pb-12 pt-7 sm:px-6 md:px-8 md:pt-10">
      {#if pane !== 'research' || !selected}<div class="mb-7 flex items-start gap-3">
        <div class="flex size-10 shrink-0 items-center justify-center rounded-2xl bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-200">
          {#if pane === 'research'}<GlobeAlt className="size-5" />{:else}<Sparkles className="size-5" />{/if}
        </div>
        <div class="min-w-0">
          <h1 class="text-xl font-semibold tracking-tight text-gray-900 dark:text-white sm:text-2xl">{pane === 'research' ? 'Research' : 'Assistant'}</h1>
          <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">{pane === 'research' ? 'Start a research run and follow its progress.' : 'Updates and settings for your ongoing work.'}</p>
        </div>
      </div>
      {/if}
      <p role="status" class={pane === 'research' ? 'mb-6 text-xs leading-5 text-gray-500 dark:text-gray-400' : 'mb-6 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm leading-5 text-amber-950 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200'}>
        {#if capabilities?.research_mode === 'synthetic'}
          Owner preview: research replies are synthetic test fixtures; no model or tools run.{pane === 'assistant' ? ' Memory controls are live.' : ''}
        {:else if capabilities?.research_mode === 'unverified'}
          Owner preview: research replies are model-generated and unverified. Check sources and findings before relying on them.{pane === 'assistant' ? ' Memory controls are live.' : ''}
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
          <div class="mx-auto w-full max-w-3xl" aria-label="Research conversation">
            {#if !selected}
              <div class="flex min-h-48 flex-col items-center justify-center text-center text-gray-500 dark:text-gray-400"><GlobeAlt className="size-7" /><h2 class="mt-4 text-xl font-semibold text-gray-800 dark:text-gray-100">What would you like to research?</h2><p class="mt-2 text-sm">Describe a topic to start a research session.</p></div>
            {:else}
              <div class="space-y-6">
                {#each selected.state.instructions?.length ? selected.state.instructions : [selected.state.request.brief] as item, index (index)}
                  <div class="flex justify-end"><div class="max-w-[90%] rounded-3xl bg-gray-50 px-4 py-2 text-sm leading-6 text-gray-900 dark:bg-gray-850 dark:text-gray-100"><p class="whitespace-pre-wrap break-words" style={item.length > 300 && !expandedMessages.has(index) ? 'display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden;' : ''}>{item}</p>{#if item.length > 300}<button type="button" class="mt-1 text-xs font-medium text-gray-500 hover:text-gray-800 dark:hover:text-gray-200" aria-expanded={expandedMessages.has(index)} on:click={() => toggleMessage(index)}>{expandedMessages.has(index) ? 'Show less' : 'Show more'}</button>{/if}</div></div>
                  {#each clarifications.filter(question => question.revision === index + 1) as question (question.id)}
                    <section aria-label="Research questions" class="flex gap-3 text-sm text-gray-700 dark:text-gray-200" data-question-id={question.id}>
                      <div class="mt-0.5 shrink-0 text-gray-500"><Sparkles className="size-5" /></div>
                      <div class="min-w-0 flex-1 space-y-2">
                        <p class="font-medium">Clarifying questions</p>
                        <ol class="list-decimal space-y-2 pl-5">{#each question.questions as text}<li class="whitespace-pre-wrap break-words">{text}</li>{/each}</ol>
                        {#if question.answered_at}<p class="text-xs text-gray-500">Answered</p>{:else if question.revision !== selected.state.revision}<p class="text-xs text-gray-500">The brief changed before these questions were answered.</p>{:else if terminal}<p class="text-xs text-gray-500">This run ended with unanswered questions. Start a new research run with these details.</p>{:else}<p class="text-xs text-gray-500">Answer below. You can say you are unsure and ask for explicit scenarios.</p>{/if}
                      </div>
                    </section>
                    {#if question.answer != null && selected.state.instructions[question.revision] !== question.answer}<div class="flex justify-end"><p class="max-w-[90%] whitespace-pre-wrap break-words rounded-3xl bg-gray-50 px-4 py-2 text-sm dark:bg-gray-850">{question.answer}</p></div>{/if}
                  {/each}
                {/each}
                {#if clarificationUnavailable}<p role="status" class="text-xs text-gray-500">Conversation questions are temporarily unavailable. Select this session to retry.</p>{/if}
                <section aria-label="Research progress" class="flex gap-3 text-sm text-gray-700 dark:text-gray-200">
                  <div class="mt-0.5 shrink-0 text-gray-500"><Sparkles className="size-5" /></div>
                  <div class="min-w-0 flex-1 space-y-2">
                    <div class="flex flex-wrap items-center gap-2"><h2 class="font-semibold text-gray-900 dark:text-gray-100">{terminal ? 'Research ' + selected.state.status : progress?.phase === 'finalize' && progress?.wrapping_up ? 'Wrapping up research' : progress ? currentPhaseLabel(progress) : 'Research in progress'}</h2>{#if !terminal && !awaitingInput && selected.state.status !== 'paused'}<Spinner className="size-4" />{/if}</div>
                    <p class="text-xs text-gray-500">Status: {selected.state.status}</p>
                    {#if progress?.stop_reason}<p role="status" class="text-sm text-gray-600 dark:text-gray-300">{stopReasonLabel(progress.stop_reason)}</p>{/if}
                    {#if progress?.phase === 'plan' && progress.current_step}<div class="space-y-1 text-xs text-gray-500" aria-label="Planning step details"><p class="capitalize">Step: {progress.current_step.status.replace(/_/g, ' ')}</p>{#if progress.current_step.started_at}<p>Step started {localTime(progress.current_step.started_at)}{#if !['completed','cancelled','failed'].includes(progress.current_step.status)} · {elapsed(progress.current_step.started_at, clockNow)}{/if}</p>{#if ['completed','cancelled','failed'].includes(progress.current_step.status)}<p>Last recorded update {localTime(progress.current_step.updated_at)}</p>{/if}{:else}<p>Step start time unavailable · Last recorded update {localTime(progress.current_step.updated_at)}</p>{/if}<p>Planning elapsed {elapsed(progress.current_step.parent_started_at, terminal ? Date.parse(progress.updated_at) : clockNow)}</p></div>{/if}
                    {#if awaitingInput && !clarification && !clarificationUnavailable}<p class="text-xs text-gray-500">Loading questions…</p>{/if}
                    {#if progress?.wrapping_up && !terminal}<p class="text-sm text-gray-600 dark:text-gray-300">Wrapping up the available work for a report. Any unfinished work will be called out.</p>{/if}
                    {#if progress}
                      {#if progress.counts.planned > 0}<p class="text-sm text-gray-600 dark:text-gray-300">{progress.counts.completed} of {progress.counts.planned} tasks completed{progress.counts.active ? ` · ${progress.counts.active} active` : ''}</p>{/if}
                      {#if progress.counts_by_type && progress.counts_by_type.edit.planned > 0}<p class="text-xs text-gray-500">{progress.counts_by_type.research.completed} of {progress.counts_by_type.research.planned} investigator jobs complete · {progress.counts_by_type.edit.completed} of {progress.counts_by_type.edit.planned} edit jobs complete</p>{/if}
                      {#if progress.tasks.length}<ul class="max-h-64 space-y-1 overflow-y-auto text-xs text-gray-500 dark:text-gray-400">{#each progress.tasks as task}<li class="break-words"><span class="font-medium">{task.type === 'edit' ? 'Editor' : 'Investigator'}:</span> {task.label} <span class="capitalize">· {task.status.replace(/_/g,' ')}</span>{#if task.stop_reason}<p class="mt-1">Investigator note: {task.stop_reason}</p>{/if}{#if task.next_action}<p>Suggested next step: {task.next_action}</p>{/if}</li>{/each}</ul>{/if}
                      <p class="text-xs text-gray-500">{progress.clock_started === false ? 'Research clock has not started' : `Elapsed ${elapsed(progress.started_at, terminal ? Date.parse(progress.updated_at) : clockNow)}`}</p>
                    {:else if progressUnavailable}<p class="text-xs text-gray-500">Detailed progress is temporarily unavailable.</p>{/if}
                    {#if progress?.evidence?.protocol === 'incremental_evidence_v1' && progress.evidence.counts}
                      <section aria-label="Saved evidence" class="space-y-2 py-2">
                        <h3 class="text-sm font-medium">Saved evidence</h3>
                        <p class="text-xs text-gray-500">{progress.evidence.counts.copied_passages} copied passages · {progress.evidence.counts.source_urls} source URLs · {progress.evidence.counts.checkpoints} checkpoints · {progress.evidence.counts.claims_with_quote_links} claims with quote links</p>
                        <p class="text-xs text-gray-500">Saved passages and quote links show source provenance, not independent verification of a claim.</p>
                        {#if progress.evidence.coverage}<details class="text-xs text-gray-500"><summary class="cursor-pointer">Evidence by question ({progress.evidence.coverage.requirements.length})</summary><p class="mt-2">Evidence presence is shown separately from whether a question has been adequately answered.</p><ul class="mt-2 space-y-2">{#each progress.evidence.coverage.requirements as requirement}<li><p class="text-gray-700 dark:text-gray-300">{requirement.question}</p><p>{requirement.checkpoints} saved checkpoints · {requirement.planned_packets} planned packets</p></li>{/each}</ul>{#if progress.evidence.coverage.unknowns.length}<h4 class="mt-3 font-medium">Explicitly unknown</h4><ul class="mt-1 list-disc space-y-1 pl-4">{#each progress.evidence.coverage.unknowns as unknown}<li>{unknown.description}</li>{/each}</ul>{/if}</details>{/if}
                        <section aria-label="Investigator usage" class="space-y-1 text-xs text-gray-500">
                          {#if progress.evidence.usage?.provider_reported}<p>Provider-reported tokens: {progress.evidence.usage.provider_reported.total_tokens.toLocaleString()} across {progress.evidence.usage.settled_turns} settled turns</p><p>Input {progress.evidence.usage.provider_reported.prompt_tokens.toLocaleString()} · Output {progress.evidence.usage.provider_reported.output_tokens.toLocaleString()}</p>{:else}<p>Provider-reported token usage is unavailable.</p>{/if}
                          {#if progress.evidence.usage}<p>Budget charge: {progress.evidence.usage.budget_charge_tokens.toLocaleString()} tokens · {progress.evidence.usage.turns_reserved} reserved turns · {progress.evidence.usage.searches_used} charged searches</p>{/if}
                          <p>Reported usage covers settled investigator responses; missing usage is unknown. Budget charge and actual usage are separate, and provider counts are not independently verified.</p>
                        </section>
                        {#if progress.evidence.review}<section aria-label="Reviewer-assessed coverage" class="space-y-2 text-xs text-gray-500"><h4 class="font-medium">Reviewer-assessed coverage</h4><p>This is the model reviewer's assessment of the reviewed draft, separate from saved evidence and publication validity.</p>{#if progress.evidence.review.coverage?.length}<ul class="space-y-2">{#each progress.evidence.review.coverage as assessment}<li><p class="text-gray-700 dark:text-gray-300">{coverageQuestion(assessment.requirement_id)}</p><p class="font-medium">{coverageStatusLabel(assessment.status)}</p><p>{assessment.explanation}</p><p>{assessment.evidence_claim_ids.length} cited claims</p></li>{/each}</ul>{:else}<p>Coverage assessment is unknown for this review.</p>{/if}</section>{/if}
                        {#if progress.evidence.review}<details class="text-xs text-gray-500"><summary class="cursor-pointer">Validity review</summary><p class="mt-2">{progress.evidence.review.approved ? 'A reviewer accepted the exact draft for publication validity. Coverage is assessed separately; findings remain unverified.' : 'The latest draft has not been approved for publication.'}</p>{#if progress.evidence.review.issues.length}<ul class="mt-2 space-y-2">{#each progress.evidence.review.issues as issue}<li><p class="capitalize">{issue.severity} · {issue.kind.replace(/_/g,' ')}</p><p>{issue.description}</p><p>Acceptance: {issue.acceptance}</p></li>{/each}</ul>{/if}</details>{/if}
                      </section>
                    {/if}
                    {#if progress?.latest_artifact?.kind === 'draft' && progress.latest_artifact.provisional === true}<button type="button" class="text-sm font-medium underline" on:click={openProvisionalDraft}>View provisional draft</button><p class="text-xs text-gray-500">A saved working report; research or review may still change it.</p>{/if}
                    <details class="text-xs text-gray-500"><summary class="cursor-pointer py-1 hover:text-gray-800 dark:hover:text-gray-200">Run details and controls</summary><p class="mt-2">Revision {selected.state.revision}{progress?.cycle ? ` · Cycle ${progress.cycle}` : ''}{progress?.max_concurrency ? ` · Max concurrent investigators ${progress.max_concurrency}` : ''} · {streamMessage}{#if progress} · Last recorded update {localTime(progress.updated_at)}{/if}</p><div class="mt-2 flex flex-wrap gap-3"><button disabled={busy || !['queued','running'].includes(selected.state.status)} class="hover:underline disabled:opacity-40" on:click={() => command('pause')}>Pause</button><button disabled={busy || selected.state.status !== 'paused'} class="hover:underline disabled:opacity-40" on:click={() => command('resume')}>Resume</button><button disabled={busy || terminal || selected.state.status === 'cancelling'} class="hover:underline disabled:opacity-40" on:click={() => command('cancel')}>Cancel run</button><button type="button" aria-expanded={draftsOpen} class="hover:underline" on:click={toggleDrafts}>Drafts</button></div></details>
                    {#if draftsOpen}
                      <section aria-label="Saved drafts" class="space-y-3 rounded-xl border border-gray-200 p-3 dark:border-gray-700">
                        <h3 class="font-medium">Saved drafts</h3><p class="text-xs text-gray-500">May be unfinished or rejected; use the published report for the final result.</p>
                        {#if draftError}<p role="status" class="text-xs text-gray-500">{draftError}</p>{/if}
                        {#if draftsLoading}<p class="text-xs text-gray-500">Loading draft…</p>{:else if !drafts.length}<p class="text-xs text-gray-500">No saved drafts yet.</p>{/if}
                        <ul class="space-y-1">{#each drafts as draft}<li><button type="button" disabled={draftsLoading} class="text-left text-xs underline disabled:opacity-40" on:click={() => viewDraft(draft.id)}>{draft.provisional === true ? 'Provisional draft' : 'Draft'} · revision {draft.revision} · {localTime(draft.created_at)}{draft.partial ? ' · Partial' : ''}</button></li>{/each}</ul>
                        {#if draftArtifact}<article aria-label="Unpublished draft" class="space-y-2"><p class="text-xs font-medium text-amber-800 dark:text-amber-200">{draftArtifact.provisional === true ? 'Provisional draft · not approved for publication' : 'Unpublished draft · not the final report'}{partialReport(draftArtifact.content) ? ' · Partial' : ''}</p><div class="prose prose-sm max-w-none break-words dark:prose-invert"><Markdown id="agent-draft-{draftArtifact.id}" content={reportText(draftArtifact.content)} allowHtml={false} allowRemoteContent={false} allowEmbeds={false} editCodeBlock={false} /></div></article>{/if}
                      </section>
                    {/if}
                    {#if artifact}
                      <section class="space-y-3 pt-3" aria-label="Report"><h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">{partialReport(artifact.content) ? 'Partial report' : 'Report'} <span class="ml-1 rounded-md bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">{artifact.test_only ? 'Test only' : 'Unverified'}</span></h3>{#if partialReport(artifact.content)}<p role="status" class="rounded-lg bg-amber-50 p-3 text-xs text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">This report is partial. Some planned work was not completed.</p>{#if reportGaps(artifact.content).length}<details class="text-xs text-gray-500"><summary class="cursor-pointer">Unfinished work ({reportGaps(artifact.content).length})</summary><ul class="mt-2 list-disc space-y-1 pl-4">{#each reportGaps(artifact.content) as gap}<li class="break-words">{gap}</li>{/each}</ul></details>{/if}{/if}<div class="prose prose-sm max-w-none break-words text-gray-700 dark:prose-invert dark:text-gray-200"><Markdown id="agent-report-{selected.id}" content={reportText(artifact.content)} allowHtml={false} allowRemoteContent={false} allowEmbeds={false} editCodeBlock={false} /></div></section>
                    {/if}
                  </div>
                </section>
              </div>
            {/if}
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
                        <div class="min-w-0 flex-1"><p class="break-words text-sm font-medium text-gray-800 dark:text-gray-200">{item.title}</p><p class="mt-1 text-xs capitalize text-gray-500">{item.status}{item.test_only ? ' · Test only' : ''}{item.read_at ? '' : ' · Unread'}</p>{#if item.reason === 'clarification_required'}<p class="mt-2 text-xs text-amber-800 dark:text-amber-200">This scheduled brief needs more detail before research can start.</p>{#if item.clarification}<ol class="mt-2 list-decimal space-y-1 pl-4 text-xs text-gray-600 dark:text-gray-300">{#each item.clarification.questions as question}<li class="break-words">{question}</li>{/each}</ol>{/if}<p class="mt-2 text-xs text-gray-500">Start a new research run or replace this schedule with a clearer brief.</p>{/if}<div class="mt-2 flex flex-wrap gap-x-4 gap-y-1"><button disabled={busy} on:click={() => inboxAction(item, 'open')} class="text-xs font-medium text-gray-700 hover:underline disabled:opacity-40 dark:text-gray-300">View run</button>{#if !item.read_at}<button disabled={busy} on:click={() => inboxAction(item, 'read')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Mark read</button>{/if}<button disabled={busy} on:click={() => inboxAction(item, 'dismiss')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Dismiss</button></div></div>
                      </article>
                    {/each}
                  </div>
                {/if}
              </section>
            {:else if assistantSection === 'memories'}
              <section aria-label="Memories" class="pt-7">
                <h2 class="text-base font-semibold text-gray-900 dark:text-gray-100">Memories</h2>
                <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">Context your assistant can remember. Unconfirmed memories expire after 30 days.</p>
                <form class="mt-5 flex gap-2" on:submit|preventDefault={searchMemories}><label class="sr-only" for="memory-search">Search confirmed memories</label><input id="memory-search" bind:value={memoryQuery} maxlength="512" placeholder="Search confirmed memories" class="min-w-0 flex-1 rounded-xl border border-gray-200 bg-transparent px-3 py-2 text-sm dark:border-gray-700" /><button disabled={memorySearchBusy || !memoryQuery.trim()} class="text-sm disabled:opacity-40">Search</button></form>
                <p class="mt-2 text-xs text-gray-500">Search stays private. Context is never attached to research automatically.</p>
                {#if memoryResults.length}<section aria-label="Memory search results" class="mt-3 space-y-3 rounded-xl border border-gray-200 p-3 dark:border-gray-700">{#each memoryResults as memory}<label class="flex items-start gap-2 text-sm"><input type="checkbox" checked={memorySelected.has(memory.id)} on:change={(event) => selectMemory(memory.id, event.currentTarget.checked)} class="mt-1 shrink-0" /><span class="whitespace-pre-wrap break-words">{memory.content}</span></label>{/each}<button type="button" disabled={!memorySelected.size} on:click={copyMemoryContext} class="text-xs font-medium underline disabled:opacity-40">Copy selected context</button></section>{/if}
                {#if memoryNotice}<p role="status" class="mt-2 text-xs text-gray-500">{memoryNotice}</p>{/if}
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
                      <article class="py-4"><p class="break-words text-sm font-medium">{schedule.name}</p><p class="mt-1 text-xs text-gray-500">Every {intervalLabel(schedule.interval_seconds)} · {schedule.state} · sync {schedule.sync_state}</p>{#if schedule.next_action_at}<p class="mt-1 text-xs text-gray-500">Next: {localTime(schedule.next_action_at)}</p>{/if}{#if schedule.last_error}<p class="mt-1 break-words text-xs text-red-600 dark:text-red-300">{schedule.last_error === 'clarification_required' ? 'Paused because this brief needs more detail. See your inbox for the questions.' : schedule.last_error}</p>{/if}<div class="mt-2 flex flex-wrap gap-x-4 gap-y-1"><button disabled={busy || !schedulesEnabled || schedule.state !== 'active'} on:click={() => scheduleAction(schedule.id, 'run')} class="text-xs font-medium text-gray-700 hover:underline disabled:opacity-40 dark:text-gray-300">Run now</button>{#if schedule.state === 'active'}<button disabled={busy} on:click={() => scheduleAction(schedule.id, 'pause')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Pause</button>{:else if schedule.state === 'paused'}<button disabled={busy || !schedulesEnabled} on:click={() => scheduleAction(schedule.id, 'resume')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Resume</button>{/if}<button disabled={busy} on:click={() => scheduleAction(schedule.id, 'delete')} class="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40 dark:hover:text-gray-200">Delete</button></div></article>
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
  {#if pane === 'research' && access && !loading}
    <footer class="shrink-0 px-4 pb-4 pt-2 sm:px-6"><form class="mx-auto max-w-3xl" on:submit|preventDefault={() => selected ? sendInstruction() : createRun()}>{#if !selected}<div class="mb-2 flex flex-wrap items-center gap-2 text-xs text-gray-500"><label for="research-concurrency">Max concurrent investigators</label><select id="research-concurrency" bind:value={maxConcurrency} disabled={busy || !researchAvailable} class="rounded-lg border border-gray-200 bg-transparent px-2 py-1 dark:border-gray-700">{#each [1,2,4,6,14] as limit}<option value={limit}>{limit}</option>{/each}</select><p class="basis-full">The planner chooses the tasks; this limits how many can run at once.</p></div>{/if}<MessageComposerShell><label class="sr-only" for={selected ? 'instruction' : 'brief'}>{selected ? awaitingInput ? 'Answer research questions' : 'Add instruction' : 'Research brief'}</label>{#if selected}<textarea id="instruction" bind:value={instruction} disabled={!canInstruct || busy} maxlength="16000" rows="2" placeholder={terminal ? 'This research session has ended' : awaitingInput ? 'Answer the questions…' : 'Add an instruction…'} on:keydown={composerKey} class="max-h-48 w-full resize-y bg-transparent px-4 pt-3 text-sm outline-none placeholder:text-gray-400 disabled:opacity-50"></textarea>{:else}<textarea id="brief" bind:value={brief} disabled={busy || !researchAvailable} required maxlength="16000" rows="2" placeholder="What would you like to research?" on:keydown={composerKey} class="max-h-48 w-full resize-y bg-transparent px-4 pt-3 text-sm outline-none placeholder:text-gray-400 disabled:opacity-50"></textarea>{/if}<div class="flex justify-end px-3 pb-3"><button type="submit" disabled={busy || (selected ? !canInstruct || !instruction.trim() : !researchAvailable || !brief.trim())} class="rounded-full bg-gray-900 px-4 py-2 text-sm font-medium text-white hover:bg-gray-700 disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900">{selected ? awaitingInput ? 'Continue research' : 'Send instruction' : 'Start research'}</button></div></MessageComposerShell></form></footer>
  {/if}
</div>
