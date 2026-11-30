<!-- /music: keyless, URL-driven discovery. Songs, Playlists and Albums tabs
     read one Deezer genre chart each, filtered by genre chips; a free-text
     search or pasted link still leads the page when a query is active. Every
     chart pair owns its loading/error state, so one failed read costs only
     its own tab. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicPlaylistRow, MusicRepairPayload, MusicTrackRow } from '../lib/api';
  import { navigate, pathFor, route } from '../lib/router.svelte';
  import {
    chartError,
    chartLoading,
    chartRows,
    genres,
    loadChart,
    retryChart,
    runSearch,
    searchError,
    searchMode,
    searchPlaylist,
    searchRows,
    status,
    type MusicTab,
  } from '../lib/stores/music.svelte';
  import { refreshIfStale as refreshWatches } from '../lib/stores/playlists.svelte';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';
  import MusicCollectionCard from './MusicCollectionCard.svelte';
  import MusicCollectionDetail from './MusicCollectionDetail.svelte';
  import MusicTrackCard from './MusicTrackCard.svelte';

  const TABS: ReadonlyArray<{ id: MusicTab; label: string }> = [
    { id: 'songs', label: 'Songs' },
    { id: 'playlists', label: 'Playlists' },
    { id: 'albums', label: 'Albums' },
  ];

  const query = $state({ text: '' });
  const box = $state({
    selected: null as { collection: MusicPlaylistRow; kind: 'playlist' | 'album' } | null,
    repairing: false,
    repairReport: null as MusicRepairPayload | null,
    repairError: null as string | null,
  });

  const match = $derived(route());
  const tab = $derived<MusicTab>(
    match?.params?.tab === 'playlists' || match?.params?.tab === 'albums'
      ? match.params.tab
      : 'songs',
  );
  const genre = $derived(match?.params?.genre ?? '0');
  const rows = $derived(chartRows(tab, genre));
  const chartErr = $derived(chartError(tab, genre));
  const loading = $derived(chartLoading(tab, genre));
  const chips = $derived(genres());
  const found = $derived(searchRows());
  const openedPlaylist = $derived(searchMode() === 'link' ? searchPlaylist() : null);
  const trackRows = $derived(tab === 'songs' ? (rows as MusicTrackRow[]) : []);
  const collectionRows = $derived(
    tab === 'playlists' || tab === 'albums' ? (rows as MusicPlaylistRow[]) : [],
  );

  let lastFilter = '';
  $effect(() => {
    const filter = `${tab}:${genre}`;
    // Back/Forward can change the filter without going through a button, so an
    // inline detail from the old pair is closed here too.
    if (lastFilter !== '' && lastFilter !== filter) box.selected = null;
    lastFilter = filter;
    void loadChart(tab, genre);
  });

  // The badges and monitor action read the watch list, which is a local
  // database read with no network cost.
  $effect(() => {
    void refreshWatches(60_000);
  });

  function musicPath(nextTab: MusicTab, nextGenre: string): string {
    return pathFor('music', { tab: nextTab, genre: nextGenre === '0' ? '' : nextGenre });
  }

  function selectTab(next: MusicTab): void {
    box.selected = null;
    navigate(musicPath(next, genre));
  }

  function selectGenre(id: string): void {
    box.selected = null;
    navigate(musicPath(tab, id));
  }

  function submitSearch(): void {
    box.selected = null;
    void runSearch(query.text);
  }

  function openCollection(collection: MusicPlaylistRow, kind: 'playlist' | 'album'): void {
    box.selected = { collection, kind };
  }

  async function repairMusic(): Promise<void> {
    const approved = await askConfirmation({
      id: 'music-repair',
      title: 'Repair existing music',
      message:
        'Re-read source metadata and re-tag or rename tracks already in your music library. Files referenced by paused watches are skipped; this cannot be undone automatically.',
      kind: 'danger',
      confirmLabel: 'Repair music',
    });
    if (!approved) return;
    box.repairing = true;
    box.repairError = null;
    box.repairReport = null;
    try {
      const result = await api.musicRepair(true);
      box.repairReport = result;
      pushToast({
        message: `Repair complete: ${result.repaired} repaired, ${result.skipped} skipped, ${result.failed} failed`,
        kind: result.failed > 0 ? 'error' : 'info',
      });
    } catch (failure) {
      box.repairError = failure instanceof Error ? failure.message : String(failure);
      pushToast({ message: box.repairError, kind: 'error' });
    } finally {
      box.repairing = false;
    }
  }
</script>

<div class="flex flex-col gap-6" data-testid="music-page">
  <header class="flex flex-wrap items-center justify-between gap-4">
    <div>
      <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight">Music</h1>
      <p class="mt-1 text-xs sm:text-sm text-slate-400">
        Global charts by genre — read without a key, account or paid tier
      </p>
    </div>
    <div class="inline-flex flex-wrap items-center gap-2">
      <button
        type="button"
        class="rounded-xl px-4 py-2 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-xs font-semibold text-slate-200 hover:text-white transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        data-testid="music-repair"
        disabled={box.repairing}
        onclick={() => void repairMusic()}
      >
        {box.repairing ? 'Repairing…' : 'Repair existing music'}
      </button>
      <button
        type="button"
        class="rounded-xl px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold cursor-pointer"
        data-testid="music-watches-link"
        onclick={() => navigate('/playlists')}
      >
        Playlist watches
      </button>
    </div>
  </header>

  {#if box.repairError !== null}
    <div class="rounded-xl px-4 py-3 bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs" data-testid="music-repair-error" role="status">
      Repair failed: {box.repairError}
    </div>
  {/if}
  {#if box.repairReport}
    <div class="rounded-xl px-4 py-3 bg-onyx-surface border border-onyx-border text-xs flex flex-col gap-2" data-testid="music-repair-report" role="status">
      <p class="font-semibold text-slate-200">
        Repair complete:
        <span data-testid="repair-count-repaired">{box.repairReport.repaired} repaired</span>,
        <span data-testid="repair-count-skipped">{box.repairReport.skipped} skipped</span>,
        <span data-testid="repair-count-failed">{box.repairReport.failed} failed</span>
      </p>
      {#each box.repairReport.results as result (result.title)}
        <p class="text-slate-400" data-testid="music-repair-result" data-status={result.status}>
          {result.title} · {result.status}{result.reason ? ` · ${result.reason}` : ''}
        </p>
      {/each}
    </div>
  {/if}

  <!-- Search field: free text, or a pasted source link -->
  <div class="flex flex-wrap items-center gap-3 rounded-2xl p-3 bg-onyx-surface/70 border border-onyx-border" data-testid="music-search">
    <input
      class="min-w-0 flex-1 rounded-lg bg-onyx-obsidian border border-onyx-border px-3 py-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
      type="search"
      data-testid="music-query-input"
      placeholder="Artist and song, or paste a playlist link"
      aria-label="Music search"
      bind:value={query.text}
      onkeydown={(event: KeyboardEvent) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          submitSearch();
        }
      }}
      onchange={submitSearch}
    />
  </div>

  {#if query.text.trim() !== ''}
    <!-- Search results lead the page: the thing someone searched for, or the
         pasted playlist they came to open, comes before the charts. -->
    <section class="flex flex-col gap-3" data-testid="music-search-results" aria-label="Music search results">
      {#if openedPlaylist}
        <MusicCollectionDetail
          collection={openedPlaylist}
          kind={openedPlaylist.kind === 'album' ? 'album' : 'playlist'}
          initialTracks={openedPlaylist.tracks}
          initialComplete={openedPlaylist.complete}
          onBack={() => {
            query.text = '';
            void runSearch('');
          }}
        />
      {:else}
        <h2 class="text-base sm:text-lg font-bold text-white">“{query.text.trim()}”</h2>
      {/if}
      {#if searchError() !== null}
        <div
          class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm"
          data-testid="error-search"
          role="status"
          aria-live="polite"
        >
          <span data-testid="error-search-message">{searchError()}</span>
        </div>
      {/if}
      {#if found.length > 0}
        <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4" data-testid="search-grid">
          {#each found as row (String(row.source_id) || row.title)}
            <div data-testid="music-search-row" data-kind="track">
              <MusicTrackCard track={row} testIdPrefix="search" />
            </div>
          {/each}
        </div>
      {:else if searchError() === null && !openedPlaylist}
        <p class="text-xs text-slate-500" data-testid="music-search-empty" role="status">
          No music matched “{query.text.trim()}”.
        </p>
      {/if}
    </section>
  {/if}

  <section class="flex flex-col gap-3" data-testid="music-chart" aria-label="Music charts">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="inline-flex flex-wrap gap-1 rounded-xl bg-onyx-surface/70 border border-onyx-border p-1" data-testid="music-tabs" role="tablist" aria-label="Chart type">
        {#each TABS as item (item.id)}
          <button
            class="rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer {tab === item.id
              ? 'bg-indigo-600 text-white'
              : 'text-slate-300 hover:text-white hover:bg-onyx-raised'}"
            type="button"
            role="tab"
            data-testid="music-tab"
            data-tab={item.id}
            aria-selected={tab === item.id}
            onclick={() => selectTab(item.id)}
          >
            {item.label}
          </button>
        {/each}
      </div>
      <button
        type="button"
        class="rounded-xl px-3 py-1.5 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-xs font-semibold text-slate-200 hover:text-white transition-colors cursor-pointer"
        data-testid="music-refresh"
        onclick={() => void retryChart(tab, genre)}
      >
        Refresh
      </button>
    </div>

    <div class="flex flex-wrap items-center gap-2" data-testid="music-genres" aria-label="Genres">
      {#each chips as chip (chip.id)}
        <button
          class="rounded-full px-3 py-1 text-[11px] font-semibold border transition-colors cursor-pointer {genre === chip.id
            ? 'bg-indigo-600/25 border-indigo-500/50 text-indigo-200'
            : 'bg-onyx-surface border-onyx-border text-slate-400 hover:text-white'}"
          type="button"
          data-testid="music-genre"
          data-genre={chip.id}
          aria-pressed={genre === chip.id}
          onclick={() => selectGenre(chip.id)}
        >
          {chip.name}
        </button>
      {/each}
    </div>

    {#if box.selected}
      {@const selected = box.selected}
      <MusicCollectionDetail
        collection={selected.collection}
        kind={selected.kind}
        onBack={() => (box.selected = null)}
      />
    {:else}
      {#if chartErr !== null}
        <div
          class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
          data-testid="error-chart"
          role="status"
          aria-live="polite"
        >
          <span data-testid="error-chart-message">{chartErr}</span>
          <button
            class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
            type="button"
            data-testid="retry-chart"
            onclick={() => void retryChart(tab, genre)}
          >
            Retry {tab}
          </button>
        </div>
      {/if}

      {#if loading && rows.length === 0 && chartErr === null}
        <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-5 gap-4" data-testid="music-loading" aria-live="polite">
          <span class="sr-only">Loading music…</span>
          {#each [0, 1, 2, 3, 4] as _}
            <div class="rounded-2xl border border-onyx-border/60 bg-onyx-surface p-3 space-y-3">
              <div class="aspect-square rounded-xl skeleton-pulse"></div>
              <div class="h-3 w-4/5 rounded skeleton-pulse"></div>
            </div>
          {/each}
        </div>
      {:else if tab === 'songs'}
        {#if trackRows.length > 0}
          <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5" data-testid="music-chart-grid">
            {#each trackRows as track (String(track.source_id) || track.title)}
              <div data-testid="chart-row" data-source={track.source}>
                <MusicTrackCard {track} />
              </div>
            {/each}
          </div>
        {:else if chartErr === null}
          <p class="text-xs text-slate-500" data-testid="chart-empty" role="status">Nothing trending right now.</p>
        {/if}
      {:else if collectionRows.length > 0}
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="music-chart-grid">
          {#each collectionRows as collection (String(collection.playlist_id) || collection.name)}
            <div data-testid="chart-row" data-kind={collection.kind}>
              <MusicCollectionCard
                {collection}
                onOpen={() => openCollection(collection, tab === 'albums' ? 'album' : 'playlist')}
              />
            </div>
          {/each}
        </div>
      {:else if chartErr === null}
        <p class="text-xs text-slate-500" data-testid="chart-empty" role="status">No {tab} came back.</p>
      {/if}
    {/if}
  </section>

  {#if Object.keys(status()).length > 0}
    <p class="text-[11px] text-slate-600" data-testid="music-sources">
      {#each Object.entries(status()) as [name, state] (name)}
        <span data-testid="source-state" data-source={name} data-state={state.status}>{name}: {state.status}</span>
      {/each}
    </p>
  {/if}
</div>
