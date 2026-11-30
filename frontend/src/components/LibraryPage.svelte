<!-- /library: poster-card Media Library browser with instant local search,
     category/state filters, Title/Year/Size sorting, click-through to detail
     pages, Rescan Library, and isolated per-card management actions. -->
<script lang="ts">
  import { api, ApiError, formatBytes, libraryBadgeLabel } from '../lib/api';
  import { navigate, pathFor, route } from '../lib/router.svelte';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';
  import {
    isCached,
    isSyncing,
    libraryCount,
    music,
    musicCount,
    movies,
    refresh,
    refreshIfStale,
    seededTitles,
    shows,
    storageInfo,
  } from '../lib/stores/library.svelte';
  import type { LibraryMovie, LibraryMusic, LibraryShow, MediaItem } from '../lib/api';
  import MusicLibraryTree from './MusicLibraryTree.svelte';

  type FilterKey = 'all' | 'movies' | 'tv' | 'music' | 'seeding';
  type SortKey = 'title' | 'year' | 'size';
  type LibraryAction = 'remove-seed' | 'track' | 'untrack' | 'delete';

  interface LibraryRow {
    key: string;
    kind: 'movie' | 'tv' | 'music';
    name: string;
    title: string;
    // Artist and album are empty for a movie or a show and are the whole
    // identity of a track, so the search box can find a song by who sang it.
    artist: string;
    album: string;
    year: number | null;
    imdb_id: string | null;
    tmdb_id: number | null;
    seeded: boolean;
    tracked: boolean;
    missingCount: number;
    sizeMb: number;
    detail: string;
    badge: string | null;
    poster: string;
    link: string | null;
  }

  function movieRow(item: LibraryMovie): LibraryRow {
    return {
      key: `movie:${item.path || item.name}`,
      kind: 'movie',
      name: item.name,
      title: item.title || item.name,
      artist: '',
      album: '',
      year: item.year,
      imdb_id: item.imdb_id,
      tmdb_id: null,
      seeded: item.seeding,
      tracked: false,
      missingCount: 0,
      sizeMb: item.size_mb,
      detail: `${item.file_count} files · ${formatBytes(item.size_mb * 1_000_000)}`,
      badge: libraryBadgeLabel(item.seeding ? 'available' : null),
      poster: item.poster || '',
      link: item.imdb_id ? pathFor('movie', { imdbId: item.imdb_id }) : null,
    };
  }

  function showRow(item: LibraryShow): LibraryRow {
    return {
      key: `tv:${item.path || item.name}`,
      kind: 'tv',
      name: item.name,
      title: item.title || item.name,
      artist: '',
      album: '',
      year: item.year,
      imdb_id: null,
      tmdb_id: item.tmdb_id,
      seeded: item.seeding,
      tracked: item.monitored,
      missingCount: item.missing.length,
      sizeMb: 0,
      detail: `${item.seasons_count} seasons · ${item.episodes_count} episodes · ${item.missing.length} missing`,
      badge: libraryBadgeLabel(item.monitored ? 'monitored' : null),
      poster: item.poster || '',
      link: item.tmdb_id ? pathFor('tvshow', { showId: String(item.tmdb_id) }) : null,
    };
  }

  function musicRow(item: LibraryMusic): LibraryRow {
    /* A track is listed with what a person scans for: who performed it,
     * which album it sat on, and the position it held in the list it came
     * from.  A one-shot download has no watch behind it, so the position and
     * playlist lines appear only when the layout the folder names them carries
     * them — never as a guess.  The artwork is the watch's own, and the card
     * points at the watch page, because that is where a track's actions live:
     * a track has no seeding, no tracking and no daemon to remove.
     */
    const detail = [item.artist, item.album];
    if (item.watch_name) {
      detail.push(item.track_number ? `#${item.track_number} in ${item.watch_name}` : item.watch_name);
    } else if (item.track_number) {
      detail.push(`#${item.track_number}`);
    }
    detail.push(formatBytes(item.size_mb * 1_000_000));
    return {
      key: `music:${item.watch_id}:${item.path || item.source_id || item.title}`,
      kind: 'music',
      name: item.watch_name || item.name,
      title: item.title,
      artist: item.artist,
      album: item.album,
      year: null,
      imdb_id: null,
      tmdb_id: null,
      seeded: false,
      tracked: false,
      missingCount: 0,
      sizeMb: item.size_mb,
      detail: detail.filter(Boolean).join(' · '),
      badge: null,
      poster: item.cover || item.poster || '',
      // A track a watch filed points at the watch page, where its actions
      // live.  A one-shot download has no such page, so its card is plain
      // rather than a dead link.
      link: item.watch_name ? pathFor('playlists', {}) : null,
    };
  }

  const FILTERS: Array<{ key: FilterKey; label: string }> = [
    { key: 'all', label: 'All' },
    { key: 'movies', label: 'Movies' },
    { key: 'tv', label: 'TV Shows' },
    { key: 'music', label: 'Music' },
    { key: 'seeding', label: 'Seeding' },
  ];

  const SORTS: Array<{ key: SortKey; label: string }> = [
    { key: 'title', label: 'Title' },
    { key: 'year', label: 'Year' },
    { key: 'size', label: 'Size' },
  ];

  const pageState = $state({
    filter: 'all' as FilterKey,
    sort: 'title' as SortKey,
    pending: null as Promise<void> | null,
    scanning: false,
    failed: false,
    brokenPosters: {} as Record<string, boolean>,
  });

  const matchModal = $state({
    row: null as LibraryRow | null,
    query: '',
    searching: false,
    saving: false,
    results: [] as MediaItem[],
    error: null as string | null,
  });

  const syncing = $derived(isSyncing());
  const storage = $derived(storageInfo());

  $effect(() => {
    if (pageState.pending === null) {
      pageState.pending = refreshIfStale(60_000).then(
        () => void (pageState.failed = false),
        () => void (pageState.failed = true),
      );
    }
  });

  const allRows = $derived([
    ...movies().map(movieRow),
    ...shows().map(showRow),
    ...music().map(musicRow),
  ]);
  const searchQuery = $derived(route()?.params?.q ?? '');

  // A saved `/library?kind=music` bookmark reaches this view filtered to
  // downloaded tracks, so the address chooses the collection. Only a
  // *change* in the address is applied, which is what keeps a pill click on
  // the plain Library address from being undone by the URL that did not change.
  const collectionKind = $derived(route()?.params?.kind ?? '');
  let appliedKind = '';
  $effect(() => {
    const kind = collectionKind;
    if (kind === appliedKind) return;
    appliedKind = kind;
    pageState.filter = kind === 'music' ? 'music' : 'all';
  });

  function matchesFilter(row: LibraryRow): boolean {
    if (pageState.filter === 'movies') return row.kind === 'movie';
    if (pageState.filter === 'tv') return row.kind === 'tv';
    if (pageState.filter === 'music') return row.kind === 'music';
    // Seeding is a daemon state, and music never touches the daemon: a track
    // belongs in the Music filter, not here.
    if (pageState.filter === 'seeding') return row.seeded;
    return true;
  }

  function matchesSearch(row: LibraryRow): boolean {
    const needle = searchQuery.trim().toLowerCase();
    if (needle === '') return true;
    // Artist and album are how a person names a song they already own, so
    // the box matches them as readily as it matches a title.
    return (
      row.title.toLowerCase().includes(needle) ||
      row.name.toLowerCase().includes(needle) ||
      row.artist.toLowerCase().includes(needle) ||
      row.album.toLowerCase().includes(needle)
    );
  }

  function compareRows(a: LibraryRow, b: LibraryRow): number {
    if (pageState.sort === 'year') {
      return (b.year ?? -1) - (a.year ?? -1) || a.title.localeCompare(b.title);
    }
    if (pageState.sort === 'size') {
      return b.sizeMb - a.sizeMb || a.title.localeCompare(b.title);
    }
    return a.title.localeCompare(b.title);
  }

  const visibleRows = $derived(
    allRows.filter((row) => matchesFilter(row) && matchesSearch(row)).sort(compareRows),
  );

  function onSearchInput(event: Event): void {
    const input = event.currentTarget as HTMLInputElement;
    const params: Record<string, string> = { q: input.value };
    if (pageState.filter === 'music') {
      // The Music tree reads `q` from the address too, so keep the collection
      // and the open folder alongside it instead of dropping back to All.
      params.kind = 'music';
      const openFolder = route()?.params?.folder;
      if (openFolder) params.folder = openFolder;
    }
    navigate(pathFor('library', params));
  }

  function preventLinkDefault(event: MouseEvent): void {
    event.preventDefault();
  }

  function openCard(row: LibraryRow): void {
    if (row.link !== null) navigate(row.link);
  }

  function openCardOnKey(row: LibraryRow, event: KeyboardEvent): void {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      openCard(row);
    }
  }

  function initialsOf(title: string): string {
    return title
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? '')
      .join('');
  }

  async function rescanLibrary(): Promise<void> {
    if (pageState.scanning) return;
    pageState.scanning = true;
    try {
      await refresh(true);
      pageState.failed = false;
      pushToast({ message: `Library rescanned (${libraryCount()} titles)`, kind: 'success' });
    } catch (failure) {
      pageState.failed = true;
      pushToast({
        message: `Rescan failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      pageState.scanning = false;
    }
  }

  async function searchMatchCandidates(): Promise<void> {
    const row = matchModal.row;
    const q = matchModal.query.trim();
    if (!row || !q || matchModal.searching) return;
    matchModal.searching = true;
    matchModal.error = null;
    try {
      matchModal.results =
        row.kind === 'movie' ? await api.searchMovies(q) : await api.searchTv(q);
    } catch (failure) {
      matchModal.error = failure instanceof ApiError ? failure.detail : String(failure);
      matchModal.results = [];
    } finally {
      matchModal.searching = false;
    }
  }

  function openFixMatch(row: LibraryRow, event: MouseEvent): void {
    event.stopPropagation();
    matchModal.row = row;
    matchModal.query = row.title;
    matchModal.results = [];
    matchModal.error = null;
    void searchMatchCandidates();
  }

  function closeFixMatch(): void {
    matchModal.row = null;
    matchModal.results = [];
    matchModal.error = null;
  }

  async function applyFixMatch(candidate: MediaItem): Promise<void> {
    const row = matchModal.row;
    if (!row || matchModal.saving) return;
    // Fix Match posts a kind the music path never answers to, and the markup
    // never offers it on a track card: the guard is what tells the compiler
    // the same thing the view already shows.
    if (row.kind === 'music') return;
    const extId =
      row.kind === 'movie'
        ? String(candidate.imdb_id ?? candidate.id ?? '')
        : String(candidate.tmdb_id ?? candidate.id ?? '');
    if (!extId) return;
    matchModal.saving = true;
    try {
      await api.matchLibrary({
        kind: row.kind,
        name: row.name,
        external_id: extId,
        title: candidate.title ?? candidate.name ?? row.title,
        year: candidate.year ?? row.year,
        poster: candidate.poster ?? null,
      });
      await refresh(false);
      pushToast({
        message: `Matched "${row.title}" to ${candidate.title ?? candidate.name}`,
        kind: 'success',
      });
      closeFixMatch();
    } catch (failure) {
      matchModal.error = failure instanceof ApiError ? failure.detail : String(failure);
    } finally {
      matchModal.saving = false;
    }
  }

  async function runAction(row: LibraryRow, action: LibraryAction, confirm = false): Promise<void> {
    // Every action here posts to a movie/tv route: a track card shows none of
    // them, so the early return is the honest shape of the call rather than
    // a cast that would let a music kind through to a 404.
    if (row.kind === 'music') return;
    try {
      await api.libraryAction(action, row.kind, row.name, confirm);
      await refresh();
      pageState.failed = false;
      if (action === 'remove-seed') pushToast({ message: `Stopped seeding ${row.title}`, kind: 'info' });
      else if (action === 'track') pushToast({ message: `Now tracking ${row.title}`, kind: 'success' });
      else if (action === 'untrack') pushToast({ message: `Stopped tracking ${row.title}`, kind: 'info' });
      else if (action === 'delete') pushToast({ message: `Deleted ${row.title} from library`, kind: 'info' });
    } catch (failure) {
      pageState.failed = true;
      pushToast({
        message: `Action failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    }
  }

  function stopSeeding(row: LibraryRow, event: MouseEvent): void {
    event.stopPropagation();
    void runAction(row, 'remove-seed');
  }

  function toggleTrack(row: LibraryRow, event: MouseEvent): void {
    event.stopPropagation();
    void runAction(row, row.tracked ? 'untrack' : 'track');
  }

  async function deleteEntry(row: LibraryRow, event: MouseEvent): Promise<void> {
    event.stopPropagation();
    const approved = await askConfirmation({
      id: `libraryDelete:${row.kind}:${row.name}`,
      title: 'Delete library title',
      message: `Delete "${row.title}" and its files from the library? This cannot be undone.`,
      kind: 'danger',
      confirmLabel: 'Delete',
    });
    if (!approved) return;
    await runAction(row, 'delete', true);
  }
</script>

<div class="flex flex-col gap-6" data-testid="library-page">
  <!-- Header -->
  <header
    class="rounded-2xl p-5 bg-onyx-surface border border-onyx-border/80 flex flex-wrap items-center justify-between gap-4 shadow-lg shadow-black/30"
    data-testid="library-header"
  >
    <div>
      <div class="flex flex-wrap items-center gap-2.5">
        <h1 class="text-2xl font-black text-white tracking-tight">Media Library</h1>
        {#if syncing}
          <span
            class="inline-flex items-center gap-1.5 rounded-full bg-indigo-500/15 border border-indigo-400/30 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-300"
            data-testid="library-syncing"
          >
            <span class="w-2 h-2 rounded-full bg-indigo-400 animate-pulse" aria-hidden="true"></span>
            Syncing library…
          </span>
        {/if}
      </div>
      <div class="mt-1.5 flex flex-wrap items-center gap-3 text-xs">
        <span class="font-semibold text-slate-200 font-mono" data-testid="library-count">{libraryCount()} titles</span>
        <span class="text-slate-600">•</span>
        {#if musicCount() > 0}
          <span class="font-semibold text-slate-200 font-mono" data-testid="library-music-count">{musicCount()} tracks</span>
          <span class="text-slate-600">•</span>
        {/if}
        <span class="text-sky-300 font-mono" data-testid="library-seeded">{seededTitles()} seeded</span>
        {#if storage && storage.total_bytes > 0}
          <span class="text-slate-600">•</span>
          <span class="text-emerald-300 font-mono" data-testid="library-storage">
            {formatBytes(storage.free_bytes)} free
          </span>
        {/if}
      </div>
    </div>

    <button
      class="inline-flex items-center gap-2 rounded-xl px-4 py-2.5 bg-indigo-600/20 hover:bg-indigo-600 disabled:opacity-60 border border-indigo-500/35 hover:border-indigo-500 text-indigo-300 hover:text-white text-xs sm:text-sm font-semibold transition-colors cursor-pointer"
      type="button"
      disabled={pageState.scanning}
      data-testid="rescan-library"
      onclick={() => void rescanLibrary()}
    >
      {#if pageState.scanning}
        <span class="w-3.5 h-3.5 rounded-full border-2 border-current border-t-transparent animate-spin" aria-hidden="true"></span>
      {/if}
      <span>Rescan Library</span>
    </button>
  </header>

  <!-- Search + Filter Pills + Sort -->
  <div class="flex flex-wrap items-center justify-between gap-3" data-testid="library-controls">
    <div class="flex flex-wrap items-center gap-3 flex-1 min-w-0">
      <div class="relative w-full sm:w-64">
        <svg aria-hidden="true" class="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" d="M21 21l-4.35-4.35M17 11a6 6 0 11-12 0 6 6 0 0112 0z" />
        </svg>
        <input
          class="w-full rounded-xl pl-9 pr-3 py-2 bg-onyx-surface border border-onyx-border text-xs sm:text-sm text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
          type="search"
          name="q"
          placeholder="Filter library…"
          value={searchQuery}
          oninput={onSearchInput}
          data-testid="library-search-input"
        />
      </div>

      <nav
        class="inline-flex flex-wrap items-center gap-1.5 p-1 rounded-xl bg-onyx-surface border border-onyx-border"
        data-testid="library-tabs"
        data-active={pageState.filter}
        aria-label="Library filters"
      >
        {#each FILTERS as filterItem}
          {@const active = pageState.filter === filterItem.key}
          <button
            class="rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer {active
              ? 'bg-indigo-600 text-white shadow-sm'
              : 'text-slate-400 hover:text-white'}"
            type="button"
            data-testid="library-filter-pill"
            data-filter={filterItem.key}
            data-active={active}
            onclick={() => (pageState.filter = filterItem.key)}
          >{filterItem.label}</button>
        {/each}
      </nav>
    </div>

    {#if pageState.filter !== 'music'}
      <label class="flex items-center gap-2 text-xs text-slate-400" data-testid="library-sort-label">
        <span>Sort</span>
        <select
          class="rounded-xl px-3 py-2 bg-onyx-surface border border-onyx-border text-xs font-medium text-white focus:outline-none focus:border-indigo-500 cursor-pointer"
          data-testid="library-sort"
          bind:value={pageState.sort}
        >
          {#each SORTS as sortItem}
            <option value={sortItem.key}>{sortItem.label}</option>
          {/each}
        </select>
      </label>
    {/if}
  </div>

  {#if pageState.failed && !isCached()}
    <div
      class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm"
      role="status"
      aria-live="polite"
      data-testid="library-error"
    >
      <span data-testid="library-error-message">Library scan failed — try clicking Rescan Library.</span>
    </div>
  {/if}

  <!-- Music is folder-first; every other filter keeps the poster card grid. -->
  {#if pageState.filter === 'music'}
    <MusicLibraryTree />
  {:else}
  <!-- Poster Card Grid -->
  <section
    class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5"
    data-testid="library-rows"
  >
    {#if visibleRows.length === 0}
      <div class="col-span-full rounded-2xl py-16 px-6 bg-onyx-surface/70 border border-onyx-border text-center text-sm text-slate-400">
        {searchQuery ? `No library titles match “${searchQuery}”.` : 'Nothing matches these filters yet.'}
      </div>
    {/if}

    {#each visibleRows as row (row.key)}
      {@const showPoster = Boolean(row.poster) && !pageState.brokenPosters[row.key]}
      <div
        class="group rounded-2xl overflow-hidden bg-onyx-surface border border-onyx-border/80 flex flex-col shadow-md shadow-black/40 transition-colors {row.link
          ? 'cursor-pointer hover:border-indigo-500/80'
          : 'cursor-default'}"
        data-testid="library-row"
        data-kind={row.kind}
        data-seeded={row.seeded}
        data-title={row.title}
        role="button"
        tabindex="0"
        aria-label={`Open ${row.title}`}
        onclick={() => openCard(row)}
        onkeydown={openCardOnKey.bind(null, row)}
      >
        <!-- Cover artwork -->
        <div class="relative w-full aspect-[2/3] bg-onyx-raised overflow-hidden">
          {#if showPoster}
            <img
              class="w-full h-full object-cover {row.link ? 'poster-zoom' : ''}"
              src={row.poster}
              alt={`Cover for ${row.title}`}
              loading="lazy"
              onerror={() => (pageState.brokenPosters = { ...pageState.brokenPosters, [row.key]: true })}
            />
          {:else}
            <div class="w-full h-full bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/60 flex flex-col items-center justify-center p-4 text-center gap-1.5">
              <span class="text-2xl font-black tracking-wider text-slate-500/80">{initialsOf(row.title) || '?'}</span>
              <span class="text-[11px] font-medium text-slate-400 line-clamp-3">{row.title}</span>
            </div>
          {/if}

          <div class="pointer-events-none absolute inset-x-0 bottom-0 h-1/3 bg-gradient-to-t from-black/80 via-black/30 to-transparent" aria-hidden="true"></div>

          {#if row.year}
            <span
              class="absolute top-2 right-2 rounded-md bg-black/75 backdrop-blur-sm border border-white/10 px-1.5 py-0.5 text-[10px] font-bold font-mono text-white"
              data-testid="library-year"
            >{row.year}</span>
          {/if}

          <span class="absolute top-2 left-2 rounded-md bg-black/70 backdrop-blur-sm border border-white/10 px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wider text-slate-300">
            {row.kind === 'tv' ? 'TV' : row.kind === 'music' ? 'Music' : 'Movie'}
          </span>

          <div class="absolute bottom-2 left-2 right-2 flex flex-wrap gap-1">
            {#if row.badge}
              <span
                class="inline-flex items-center rounded-md bg-emerald-500/20 border border-emerald-500/40 backdrop-blur-sm px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide text-emerald-200"
                data-testid="library-badge"
              >{row.badge}</span>
            {/if}
            {#if row.seeded}
              <span class="inline-flex items-center rounded-md bg-sky-500/25 border border-sky-400/40 backdrop-blur-sm px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide text-sky-200">
                Seeding
              </span>
            {/if}
            {#if row.missingCount > 0}
              <span class="inline-flex items-center rounded-md bg-amber-500/25 border border-amber-400/40 backdrop-blur-sm px-1.5 py-0.5 text-[9px] font-bold uppercase tracking-wide text-amber-200">
                {row.missingCount} missing
              </span>
            {/if}
          </div>
        </div>

        <!-- Metadata + Isolated Actions -->
        <div class="p-3.5 flex-1 flex flex-col justify-between gap-3">
          <div class="min-w-0 space-y-1">
            <h2
              class="text-xs sm:text-sm font-bold text-white leading-snug line-clamp-2 {row.link ? 'group-hover:text-indigo-300 transition-colors' : ''}"
              data-testid="library-title"
              title={row.title}
            >
              {#if row.link}
                <a class="text-inherit" href={row.link} data-testid="library-link" onclick={preventLinkDefault}>{row.title}</a>
              {:else}
                <span data-testid="library-title-plain">{row.title}</span>
              {/if}
            </h2>
            <p class="text-[11px] text-slate-400 line-clamp-2" data-testid="library-detail">{row.detail}</p>
            {#if !row.link}
              <span class="sr-only" data-testid="library-no-action">Unmatched disk entry</span>
            {/if}
          </div>

          <div class="flex flex-wrap items-center gap-1.5 pt-2 border-t border-onyx-border/60">
            {#if row.kind === 'tv' && row.name}
              <button
                class="flex-1 rounded-lg px-2 py-1.5 text-[11px] font-semibold transition-colors cursor-pointer {row.tracked
                  ? 'bg-indigo-500/15 hover:bg-indigo-600 border border-indigo-500/35 text-indigo-300 hover:text-white'
                  : 'bg-indigo-600 hover:bg-indigo-500 text-white'}"
                type="button"
                data-testid="track-toggle"
                onclick={toggleTrack.bind(null, row)}
              >{row.tracked ? 'Untrack' : 'Track'}</button>
            {/if}
            {#if row.seeded}
              <button
                class="flex-1 rounded-lg px-2 py-1.5 bg-sky-500/15 hover:bg-sky-600 border border-sky-500/35 text-sky-300 hover:text-white text-[11px] font-semibold transition-colors whitespace-nowrap cursor-pointer"
                type="button"
                data-testid="stop-seeding"
                onclick={stopSeeding.bind(null, row)}
              >Stop seeding</button>
            {/if}
            {#if row.kind !== 'music'}
              <!-- Fix Match and Delete act on a movie or a show: they post a
                   kind the music path never answers to, so a track card
                   offers no action strip at all and points at the watch
                   page instead. -->
              <button
                class="flex-1 rounded-lg px-2 py-1.5 bg-onyx-raised hover:bg-slate-700 border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors whitespace-nowrap cursor-pointer"
                type="button"
                data-testid="fix-match"
                onclick={openFixMatch.bind(null, row)}
              >Fix Match</button>
              <button
                class="flex-1 rounded-lg px-2 py-1.5 bg-rose-500/10 hover:bg-rose-600 border border-rose-500/35 text-rose-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
                type="button"
                data-testid="delete-library"
                onclick={deleteEntry.bind(null, row)}
              >Delete</button>
            {/if}
          </div>
        </div>
      </div>
    {/each}
  </section>
  {/if}

  {#if matchModal.row}
    <div
      class="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4"
      data-testid="fix-match-modal"
      role="dialog"
      aria-modal="true"
      aria-label={`Fix match for ${matchModal.row.title}`}
    >
      <div class="w-full max-w-lg rounded-2xl bg-onyx-surface border border-onyx-border shadow-2xl overflow-hidden">
        <div class="px-5 py-4 border-b border-onyx-border flex items-center justify-between gap-3">
          <div class="min-w-0">
            <h2 class="text-base font-bold text-white truncate">Fix Match</h2>
            <p class="text-xs text-slate-400 truncate">{matchModal.row.name}</p>
          </div>
          <button
            type="button"
            class="w-8 h-8 rounded-lg bg-onyx-raised border border-onyx-border text-slate-300 hover:text-white flex items-center justify-center cursor-pointer"
            data-testid="fix-match-close"
            onclick={closeFixMatch}
          >
            &times;
          </button>
        </div>

        <div class="p-5 space-y-4">
          <form
            class="flex gap-2"
            onsubmit={(e) => {
              e.preventDefault();
              void searchMatchCandidates();
            }}
          >
            <input
              type="search"
              bind:value={matchModal.query}
              placeholder="Search title…"
              data-testid="fix-match-input"
              class="flex-1 rounded-xl px-3.5 py-2 bg-onyx-obsidian border border-onyx-border text-sm text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
            />
            <button
              type="submit"
              disabled={matchModal.searching}
              data-testid="fix-match-search"
              class="rounded-xl px-4 py-2 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 text-white text-xs font-semibold cursor-pointer"
            >
              {matchModal.searching ? 'Searching…' : 'Search'}
            </button>
          </form>

          {#if matchModal.error}
            <p class="text-xs text-rose-300">{matchModal.error}</p>
          {/if}

          <div class="max-h-72 overflow-y-auto divide-y divide-onyx-border/70 rounded-xl border border-onyx-border/70 bg-onyx-obsidian/50">
            {#if matchModal.results.length === 0 && !matchModal.searching}
              <p class="p-4 text-xs text-slate-400 text-center">No candidates found yet.</p>
            {:else}
              {#each matchModal.results as candidate (String(candidate.imdb_id ?? candidate.tmdb_id ?? candidate.id ?? candidate.title))}
                <button
                  type="button"
                  disabled={matchModal.saving}
                  data-testid="fix-match-candidate"
                  class="w-full p-3 flex items-center gap-3 text-left hover:bg-white/[0.04] transition-colors cursor-pointer"
                  onclick={() => void applyFixMatch(candidate)}
                >
                  <div class="w-10 h-14 rounded bg-onyx-raised overflow-hidden shrink-0">
                    {#if candidate.poster}
                      <img src={candidate.poster} alt="" class="w-full h-full object-cover" />
                    {/if}
                  </div>
                  <div class="min-w-0 flex-1">
                    <p class="text-sm font-semibold text-white truncate">
                      {candidate.title ?? candidate.name}
                    </p>
                    <p class="text-xs text-slate-400 font-mono">
                      {candidate.year ?? '—'} · {candidate.imdb_id ?? candidate.tmdb_id ?? candidate.id}
                    </p>
                  </div>
                  <span class="text-xs font-semibold text-indigo-400">Select</span>
                </button>
              {/each}
            {/if}
          </div>
        </div>
      </div>
    </div>
  {/if}
</div>
