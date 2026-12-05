<!-- Mobile bottom nav bar: replaces the desktop sidebar below lg. -->
<script lang="ts">
  import NavIcon from './NavIcon.svelte';
  import { currentPath, navigate } from '../lib/router.svelte';
  import { isNavItemActive, navTestId, NAV_SECTIONS } from '../lib/nav';
  import type { NavItem } from '../lib/nav';
  import { musicInFlight, queueCount } from '../lib/stores/queue.svelte';

  const activePath = $derived(currentPath());
  const activeCount = $derived(queueCount() + musicInFlight());

  // The count a rail entry wears: the daemon's working list plus in-flight music tracks.
  function badgeFor(item: NavItem): number {
    return item.badge === 'queue' ? activeCount : 0;
  }

  const items = $derived(NAV_SECTIONS.flatMap((section) => section.items));
</script>

<nav
  class="lg:hidden fixed bottom-0 inset-x-0 z-40 flex items-center justify-start sm:justify-around gap-1 overflow-x-auto no-scrollbar px-2 py-1.5 bg-onyx-surface/95 backdrop-blur-md border-t border-onyx-border shadow-2xl"
  aria-label="Mobile navigation"
  data-testid="mobile-nav"
>
  {#each items as item (item.path)}
    {@const active = isNavItemActive(item.path, activePath)}
    <button
      class="relative flex flex-col items-center justify-center gap-0.5 shrink-0 min-w-[60px] flex-1 py-1 rounded-lg transition-colors cursor-pointer {active
        ? 'text-indigo-400'
        : 'text-slate-400 hover:text-slate-200'}"
      type="button"
      data-nav={item.path}
      data-testid={`mobile-${navTestId(item.path)}`}
      aria-current={active ? 'page' : undefined}
      title={item.label}
      onclick={() => navigate(item.path)}
    >
      <NavIcon icon={item.icon} className="w-5 h-5" />
      <span class="text-[10px] font-medium truncate max-w-full px-0.5">{item.shortLabel}</span>
      {#if item.badge && badgeFor(item) > 0}
        <span
          class="absolute top-0.5 right-1/2 translate-x-3.5 min-w-[15px] h-[15px] px-1 rounded-full bg-indigo-600 text-white text-[9px] font-bold leading-[15px] text-center"
          data-testid="mobile-nav-count-queue"
        >
          {badgeFor(item)}
        </span>
      {/if}
    </button>
  {/each}
</nav>
