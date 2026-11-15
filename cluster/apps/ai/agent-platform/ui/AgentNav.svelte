<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/stores';
  import { mobile, showSidebar } from '$lib/stores';
  import SearchIcon from '$lib/components/layout/Sidebar/icons/Search.svelte';
  import Sparkles from '$lib/components/icons/Sparkles.svelte';

  let allowed = false;
  onMount(async () => {
    try {
      const response = await fetch('/api/agent-platform-bridge/access', {
        headers: { authorization: `Bearer ${localStorage.token || ''}` }
      });
      allowed = response.ok;
    } catch { allowed = false; }
  });
  $: activePane = $page.url.pathname === '/agent-platform'
    ? ($page.url.searchParams.get('pane') === 'assistant' ? 'assistant' : 'research')
    : '';
  const closeOnMobile = () => { if ($mobile) showSidebar.set(false); };
</script>
{#if allowed}
  <nav aria-label="Agent platform" class="space-y-0.5 px-1">
    <a
      href="/agent-platform?pane=research"
      aria-current={activePane === 'research' ? 'page' : undefined}
      on:click={closeOnMobile}
      class="group flex items-center gap-2 rounded-xl px-2 py-1.5 transition outline-none {activePane === 'research' ? 'bg-black/[0.035] dark:bg-white/[0.045]' : 'hover:bg-gray-100 dark:hover:bg-gray-900'}"
    >
      <span class="flex size-4 shrink-0 items-center justify-center"><SearchIcon className="size-4" strokeWidth="1.5" /></span>
      <span class="flex-1 text-[0.8125rem] leading-5">Research</span>
    </a>
    <a
      href="/agent-platform?pane=assistant"
      aria-current={activePane === 'assistant' ? 'page' : undefined}
      on:click={closeOnMobile}
      class="group flex items-center gap-2 rounded-xl px-2 py-1.5 transition outline-none {activePane === 'assistant' ? 'bg-black/[0.035] dark:bg-white/[0.045]' : 'hover:bg-gray-100 dark:hover:bg-gray-900'}"
    >
      <span class="flex size-4 shrink-0 items-center justify-center"><Sparkles className="size-4" /></span>
      <span class="flex-1 text-[0.8125rem] leading-5">Assistant</span>
    </a>
  </nav>
{/if}
