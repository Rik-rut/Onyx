<!-- Mobile bottom nav bar: replaces the desktop sidebar below lg. -->
<script lang="ts">
  import NavIcon from './NavIcon.svelte';
  import { currentPath, navigate, route } from '../lib/router.svelte';
  import { isNavItemActive, navTestId, NAV_SECTIONS } from '../lib/nav';
  import type { NavItem } from '../lib/nav';
  import { queueCount } from '../lib/stores/queue.svelte';
  import { musicCount } from '../lib/stores/library.svelte';

  const activePath = $derived(currentPath());
  const activeParams = $derived(route()?.params ?? {});
  const activeCount = $derived(queueCount());
  const trackCount = $derived(musicCount());

  // The count a rail entry wears: the daemon's list and the music the
  // music path filed are different numbers, and each entry wears its own.
  function badgeFor(item: NavItem): number {
    if (item.badge === 'music') return trackCount;
    if (item.badge === 'queue') return activeCount;
    return 0;
  }

  // A collection with nothing in it gets no button: the bar is already
  // crowded, and a dead link is worse than a missing one.
  function isReachable(item: NavItem): boolean {
    return !item.hideWhenEmpty || badgeFor(item) > 0;
  }

  const items = $derived(
    NAV_SECTIONS.flatMap((section) => section.items).filter(isReachable),
  );
</script>

<nav
  class="lg:hidden fixed bottom-0 inset-x-0 z-40 flex items-center justify-start sm:justify-around gap-1 overflow-x-auto no-scrollbar px-2 py-1.5 bg-onyx-surface/95 backdrop-blur-md border-t border-onyx-border shadow-2xl"
  aria-label="Mobile navigation"
  data-testid="mobile-nav"
>
  {#each items as item (item.path)}
    {@const active = isNavItemActive(item.path, activePath, activeParams)}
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
          class="absolute top-0.5 right-1/2 translate-x-3.5 min-w-[15px] h-[15px] px-1 rounded-full {item.badge === 'music'
            ? 'bg-emerald-600'
            : 'bg-indigo-600'} text-white text-[9px] font-bold leading-[15px] text-center"
          data-testid={item.badge === 'music' ? 'mobile-nav-count-music' : 'mobile-nav-count-queue'}
        >
          {badgeFor(item)}
        </span>
      {/if}
    </button>
  {/each}
</nav>
