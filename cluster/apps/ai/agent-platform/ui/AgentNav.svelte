<script lang="ts">
  import { onMount } from 'svelte';
  let allowed = false;
  onMount(async () => {
    try {
      const response = await fetch('/api/agent-platform-bridge/access', {
        headers: { authorization: `Bearer ${localStorage.token || ''}` }
      });
      allowed = response.ok;
    } catch { allowed = false; }
  });
</script>
{#if allowed}
  <nav aria-label="Agent platform" class="px-3 py-1 flex flex-col gap-1">
    <a class="rounded-lg px-2 py-1 hover:bg-gray-100 dark:hover:bg-gray-900" href="/agent-platform?pane=research">Research</a>
    <a class="rounded-lg px-2 py-1 hover:bg-gray-100 dark:hover:bg-gray-900" href="/agent-platform?pane=assistant">Assistant</a>
  </nav>
{/if}
