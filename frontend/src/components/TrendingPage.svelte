<!-- Full-page Trending view (/trending/movies, /trending/tv, /trending/anime):
     endlessly paginated multi-column poster grid backed by /api/discover/trending. -->
<script lang="ts">
  import PosterCard from './PosterCard.svelte';
  import { ApiError, api } from '../lib/api';
  import type { MediaItem } from '../lib/api';
  import { navigate, route } from '../lib/router.svelte';

  type Category = 'movies' | 'tv' | 'anime';

  interface CategoryCache {
    items: MediaItem[];
    page: number;
    total: number;
    hasMore: boolean;
    loaded: boolean;
    degraded: boolean;
  }

  const cache = new Map<Category, CategoryCache>();

  const page = $state({
    items: [] as MediaItem[],
    page: 0,
    total: 0,
    hasMore: true,
    loading: false,
    error: null as string | null,
    activeCategory: '' as string,
    degraded: false,
  });

  let sentinel = $state<HTMLDivElement | null>(null);

  const match = $derived(route());
  const category = $derived<Category>(
    match?.params?.category === 'tv'
      ? 'tv'
      : match?.params?.category === 'anime'
        ? 'anime'
        : 'movies',
  );
  const cardKind = $derived<'movie' | 'tv' | 'anime'>(
    category === 'tv' ? 'tv' : category === 'anime' ? 'anime' : 'movie',
  );
  const heading = $derived(
    category === 'tv'
      ? 'Trending TV Shows'
      : category === 'anime'
        ? 'Trending Anime'
        : 'Trending Movies',
  );

  function itemKey(row: MediaItem): string {
    return String(row.anilist_id ?? row.imdb_id ?? row.tmdb_id ?? row.id ?? row.title ?? '');
  }

  function mergeUnique(existing: MediaItem[], incoming: MediaItem[]): MediaItem[] {
    const seen = new Set(existing.map(itemKey));
    const fresh = incoming.filter((row) => {
      const k = itemKey(row);
      if (!k || seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    return [...existing, ...fresh];
  }

  async function loadPage(cat: Category, targetPage: number): Promise<void> {
    if (page.loading) return;
    page.loading = true;
    page.error = null;
    try {
      const res = await api.trending(cat, targetPage, 20);
      if (page.activeCategory !== cat) return;
      const nextItems = targetPage === 1 ? (res.items ?? []) : mergeUnique(page.items, res.items ?? []);
      page.items = nextItems;
      page.page = res.page || targetPage;
      page.total = res.total ?? nextItems.length;
      page.hasMore = Boolean(res.has_more);
      if (targetPage === 1) page.degraded = Boolean(res.degraded);
      cache.set(cat, {
        items: nextItems,
        page: page.page,
        total: page.total,
        hasMore: page.hasMore,
        loaded: true,
        degraded: page.degraded,
      });
    } catch (failure) {
      if (page.activeCategory !== cat) return;
      page.error = failure instanceof ApiError ? failure.detail : String(failure);
    } finally {
      if (page.activeCategory === cat) {
        page.loading = false;
      }
    }
  }

  $effect(() => {
    const cat = category;
    if (page.activeCategory === cat) return;
    page.activeCategory = cat;
    const cached = cache.get(cat);
    if (cached?.loaded) {
      page.items = cached.items;
      page.page = cached.page;
      page.total = cached.total;
      page.hasMore = cached.hasMore;
      page.degraded = cached.degraded;
      page.error = null;
      page.loading = false;
    } else {
      page.items = [];
      page.page = 0;
      page.total = 0;
      page.hasMore = true;
      page.degraded = false;
      page.error = null;
      void loadPage(cat, 1);
    }
  });

  $effect(() => {
    const node = sentinel;
    const cat = category;
    if (!node || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting) && page.hasMore && !page.loading && page.page > 0) {
          void loadPage(cat, page.page + 1);
        }
      },
      { rootMargin: '240px' },
    );
    observer.observe(node);
    return () => observer.disconnect();
  });
</script>

<div class="flex flex-col gap-6" data-testid="trending-page" data-category={category}>
  <div class="flex flex-wrap items-center justify-between gap-3">
    <div class="space-y-1">
      <a
        href="/"
        class="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-white transition-colors"
        data-testid="trending-back"
        onclick={(event) => {
          event.preventDefault();
          navigate('/');
        }}
      >
        <svg aria-hidden="true" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" d="M15 19l-7-7 7-7" />
        </svg>
        <span>Back to Discover</span>
      </a>
      <div class="flex items-center gap-3">
        <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight" data-testid="trending-heading">
          {heading}
        </h1>
        {#if page.total > 0}
          <span
            class="px-2.5 py-0.5 rounded-full bg-onyx-surface border border-onyx-border text-xs font-mono text-slate-300"
            data-testid="trending-count"
          >
            {page.items.length} / {page.total}
          </span>
        {/if}
        {#if page.degraded}
          <span
            class="inline-flex items-center gap-1 rounded-md px-2 py-0.5 bg-amber-500/10 border border-amber-500/30 text-[10px] font-semibold text-amber-300"
            data-testid="trending-degraded"
            title="Live IMDb charts are unavailable; this grid shows curated picks instead."
          >
            Curated &mdash; IMDb charts unavailable
          </span>
        {/if}
      </div>
    </div>
  </div>

  {#if page.error && page.items.length === 0}
    <div
      class="rounded-2xl p-6 bg-onyx-surface border border-amber-700/40 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4"
      data-testid="trending-error"
      role="status"
    >
      <div class="space-y-1">
        <p class="text-sm font-semibold text-amber-300">Unable to load {heading}</p>
        <p class="text-xs text-slate-400">{page.error}</p>
      </div>
      <button
        type="button"
        class="rounded-xl px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition-colors cursor-pointer"
        onclick={() => void loadPage(category, 1)}
      >
        Retry
      </button>
    </div>
  {:else if page.loading && page.items.length === 0}
    <div
      class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4 sm:gap-5"
      aria-busy="true"
      data-testid="trending-loading"
    >
      {#each Array.from({ length: 12 }) as _, idx (idx)}
        <div class="space-y-2">
          <div class="aspect-[2/3] rounded-xl skeleton-pulse"></div>
          <div class="h-3.5 w-3/4 rounded skeleton-pulse"></div>
        </div>
      {/each}
    </div>
  {:else}
    <div
      class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4 sm:gap-5"
      data-testid="trending-grid"
    >
      {#each page.items as row (itemKey(row))}
        <PosterCard item={row} kind={cardKind} fluid={true} />
      {/each}
    </div>

    <div bind:this={sentinel} class="py-4 flex justify-center">
      {#if page.hasMore}
        <button
          type="button"
          disabled={page.loading}
          class="rounded-xl px-5 py-2.5 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-xs font-semibold text-slate-200 hover:text-white disabled:opacity-60 transition-colors cursor-pointer"
          data-testid="trending-load-more"
          onclick={() => void loadPage(category, page.page + 1)}
        >
          {page.loading ? 'Loading more…' : 'Load more'}
        </button>
      {:else if page.items.length > 0}
        <span class="text-xs text-slate-500">End of {heading.toLowerCase()}</span>
      {/if}
    </div>
  {/if}
</div>
