<!-- Horizontal scrollable rail of portrait poster cards with optional
     "View all" link navigating to a full-page endlessly scrolling grid. -->
<script lang="ts">
  import PosterCard from './PosterCard.svelte';
  import { navigate } from '../lib/router.svelte';
  import type { MediaItem } from '../lib/api';

  let {
    title,
    items,
    kind,
    viewAllPath = '',
    total = 0,
    degraded = false,
  }: {
    title: string;
    items: MediaItem[];
    kind: 'movie' | 'tv' | 'anime';
    viewAllPath?: string;
    total?: number;
    /** True when this rail is curated fallback data, not live charts. */
    degraded?: boolean;
  } = $props();

  let scroller = $state<HTMLDivElement | null>(null);

  function nudge(direction: -1 | 1): void {
    if (!scroller) return;
    const distance = Math.max(320, Math.round(scroller.clientWidth * 0.75));
    scroller.scrollBy?.({ left: direction * distance, behavior: 'smooth' });
  }
</script>

<section
  class="flex flex-col gap-3"
  data-testid="media-rail"
  data-rail={title}
  aria-label={title}
>
  <div class="flex items-center justify-between gap-3">
    <div class="flex items-center gap-2.5 min-w-0">
      <h2 class="text-base sm:text-lg font-bold text-white tracking-tight truncate">{title}</h2>
      {#if degraded}
        <span
          class="inline-flex items-center gap-1 rounded-md px-2 py-0.5 bg-amber-500/10 border border-amber-500/30 text-[10px] font-semibold text-amber-300 shrink-0"
          data-testid="rail-degraded"
          title="Live IMDb charts are unavailable; this rail shows curated picks instead."
        >
          Curated &mdash; IMDb charts unavailable
        </span>
      {/if}
      {#if viewAllPath}
        <a
          href={viewAllPath}
          class="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-[11px] font-semibold text-slate-300 hover:text-white transition-colors shrink-0"
          data-testid="rail-view-all"
          aria-label={`View all ${title}`}
          onclick={(event) => {
            event.preventDefault();
            navigate(viewAllPath);
          }}
        >
          <span>View all</span>
          {#if total > items.length}
            <span class="text-slate-400 font-mono">({total})</span>
          {/if}
          <svg
            aria-hidden="true"
            class="w-3.5 h-3.5"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7" />
          </svg>
        </a>
      {/if}
    </div>

    <div class="hidden sm:flex items-center gap-1.5">
      <button
        type="button"
        aria-label={`Scroll ${title} left`}
        class="w-7 h-7 rounded-lg bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-slate-400 hover:text-white flex items-center justify-center transition-colors cursor-pointer"
        onclick={() => nudge(-1)}
      >
        <svg aria-hidden="true" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" d="M15 19l-7-7 7-7" />
        </svg>
      </button>
      <button
        type="button"
        aria-label={`Scroll ${title} right`}
        class="w-7 h-7 rounded-lg bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-slate-400 hover:text-white flex items-center justify-center transition-colors cursor-pointer"
        onclick={() => nudge(1)}
      >
        <svg aria-hidden="true" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7" />
        </svg>
      </button>
    </div>
  </div>

  <div
    bind:this={scroller}
    class="rail-fade no-scrollbar flex items-start gap-3.5 sm:gap-4 overflow-x-auto pb-2"
  >
    {#each items as row (String(row.anilist_id ?? row.imdb_id ?? row.tmdb_id ?? row.id ?? row.title ?? ''))}
      <PosterCard item={row} {kind} />
    {/each}
  </div>
</section>
