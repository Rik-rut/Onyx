<!-- /music: the keyless discovery section. Two rails — trending tracks and
     curated playlists — plus a search field, each with its own inline retry
     state so one dead source costs only its own rail. Nothing here asks for a
     credential: Spotify's authenticated API is not used, and every item is
     downloadable through the music path. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicTrackRow, PlaylistWatchRow } from '../lib/api';
  import { navigate } from '../lib/router.svelte';
  import { pushToast } from '../lib/stores/ui.svelte';
  import {
    curated,
    curatedError,
    isLoaded,
    refreshIfStale,
    retryCurated,
    retryTrending,
    searchError,
    searchMode,
    searchPlaylist,
    searchRows,
    runSearch,
    status,
    trending,
    trendingError,
  } from '../lib/stores/music.svelte';
  import {
    add as addWatch,
    invalidate as invalidateWatches,
    refreshIfStale as refreshWatches,
    watches as watchedPlaylists,
  } from '../lib/stores/playlists.svelte';

  const query = $state({ text: '' });
  const box = $state({
    brokenCovers: {} as Record<string, boolean>,
    // A clip a row asked to hear: a url to play, or the reason there is none.
    // Keyed per row so a refused preview costs that row and nothing else.
    previews: {} as Record<string, { url: string; reason: string }>,
    // The curated card's Preview action lists the playlist rather than
    // counting it: a number told nobody which version of a song they would get.
    peeks: {} as Record<string, MusicTrackRow[]>,
    // A whole-playlist download is one long request; while it runs the header
    // says so, so a second click does not start a second batch.
    downloading: false,
    actionError: null as string | null,
  });

  $effect(() => {
    void refreshIfStale(30_000);
  });

  // The watched badge reads the watch list, so this page asks for it too. It
  // is a database read with no network cost, and a card that cannot say
  // "watched" invites a person to add the same playlist twice.
  $effect(() => {
    void refreshWatches(60_000);
  });

  function durationLabel(ms: number): string {
    const seconds = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    if (seconds === 0) return '';
    const minutes = Math.floor(seconds / 60);
    return `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
  }

  function initialsOf(text: string): string {
    return text
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? '')
      .join('');
  }

  function sourceLabel(source: string): string {
    return source === 'youtube_music' ? 'YouTube Music' : source === 'spotify' ? 'Spotify' : 'Deezer';
  }

  async function downloadTrack(row: { source: string; source_id: string; artist: string; title: string; album: string; duration_ms: number; track_number?: number | null }) {
    try {
      const result = await api.musicTrack({
        artist: row.artist,
        title: row.title,
        album: row.album,
        duration_ms: row.duration_ms,
        track_number: row.track_number ?? null,
        source: row.source,
        source_id: row.source_id,
      });
      box.actionError = null;
      if (result.status === 'downloaded') {
        pushToast({ message: `${row.artist} - ${row.title} is in the music library`, kind: 'info' });
      } else {
        box.actionError = result.reason ?? 'no matching audio';
        pushToast({ message: box.actionError ?? '', kind: 'error' });
      }
    } catch (failure) {
      box.actionError = failure instanceof Error ? failure.message : String(failure);
    }
  }

  async function watchPlaylist(url: string): Promise<void> {
    const outcome = await addWatch(url, 1440);
    if (outcome.ok) {
      invalidateWatches();
      pushToast({ message: outcome.message, kind: 'info' });
      return;
    }
    if (outcome.watch) {
      // The link is already watched, which is a fact about this card rather
      // than a failed action: name the watch and its counts, and let the badge
      // carry it from here on.
      invalidateWatches();
      pushToast({
        message: `Already watched: ${outcome.watch.name} · ${outcome.watch.done} of ${outcome.watch.track_count} tracks downloaded`,
        kind: 'info',
      });
      return;
    }
    pushToast({ message: outcome.message, kind: 'error' });
  }

  async function downloadAll(): Promise<void> {
    const playlist = searchPlaylist();
    const url = playlist?.url ?? '';
    if (url === '' || box.downloading) return;
    box.downloading = true;
    box.actionError = null;
    try {
      const result = await api.musicPlaylistDownload(url);
      const name = result.playlist?.name ?? playlist?.name ?? 'the playlist';
      if (result.failed > 0) {
        box.actionError = `${result.failed} track(s) of ${name} did not download`;
        pushToast({
          message: `${name}: ${result.downloaded} of ${result.downloaded + result.failed} tracks downloaded`,
          kind: 'error',
        });
      } else {
        pushToast({
          message: `All ${result.downloaded} tracks of ${name} are in the music library`,
          kind: 'info',
        });
      }
    } catch (failure) {
      box.actionError = failure instanceof Error ? failure.message : String(failure);
      pushToast({ message: box.actionError, kind: 'error' });
    } finally {
      box.downloading = false;
    }
  }

  function watchFor(row: { playlist_id: string; url?: string }): PlaylistWatchRow | undefined {
    // A watch is keyed by what it points at, so the reference is the match and
    // the pasted URL is the fallback: the same playlist can be shared with a
    // country path or extra query parameters.
    return watchedPlaylists().find(
      (watch) =>
        watch.ref === row.playlist_id || (row.url !== undefined && row.url !== '' && watch.url === row.url),
    );
  }

  function previewKey(source: string, sourceId: string, title: string): string {
    return `${source}-${sourceId || title}`;
  }

  async function previewRow(row: {
    source: string;
    source_id: string;
    artist: string;
    title: string;
    album: string;
    duration_ms: number;
  }): Promise<void> {
    const key = previewKey(row.source, row.source_id, row.title);
    try {
      const result = await api.musicPreview({
        artist: row.artist,
        title: row.title,
        album: row.album,
        duration_ms: row.duration_ms,
        source: row.source,
        source_id: row.source_id,
      });
      // Ready plays; unavailable says why in the row's own line. Neither is a
      // failed request, so the download button beside it is untouched.
      box.previews = {
        ...box.previews,
        [key]:
          result.status === 'ready' && result.url
            ? { url: result.url, reason: '' }
            : { url: '', reason: result.reason || 'no preview came back for this track' },
      };
    } catch (failure) {
      box.previews = {
        ...box.previews,
        [key]: {
          url: '',
          reason: failure instanceof Error ? failure.message : String(failure),
        },
      };
    }
  }

  async function peekPlaylist(url: string, id: string): Promise<void> {
    if (url === '' || id === '') return;
    try {
      const payload = await api.musicPlaylist(url);
      box.peeks = { ...box.peeks, [id]: payload.tracks };
    } catch (failure) {
      box.actionError = failure instanceof Error ? failure.message : String(failure);
    }
  }

  const trendingRows = $derived(trending());
  const curatedRows = $derived(curated());
  const found = $derived(searchRows());
  // The identity of the playlist a pasted link opened, or null: the search
  // section's header reads it as one value, and its null-ness is what the
  // type check narrows on.
  const openedPlaylist = $derived(searchMode() === 'link' ? searchPlaylist() : null);
  const rails = $derived(
    isLoaded() || trendingRows.length > 0 || curatedRows.length > 0 || found.length > 0,
  );
</script>

<div class="flex flex-col gap-6" data-testid="music-page">
  <header class="flex flex-wrap items-center justify-between gap-4">
    <div>
      <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight">Music</h1>
      <p class="mt-1 text-xs sm:text-sm text-slate-400">
        Trending tracks, curated playlists and songs — read without a key, account or paid tier
      </p>
    </div>
    <div class="inline-flex items-center gap-2">
      <button
        type="button"
        class="rounded-xl px-4 py-2 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-xs font-semibold text-slate-200 hover:text-white transition-colors cursor-pointer"
        onclick={() => void refreshIfStale(0)}
      >
        Refresh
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
          void runSearch(query.text);
        }
      }}
      onchange={() => {
        if (query.text.trim() !== '') void runSearch(query.text);
      }}
    />
  </div>

  {#if box.actionError}
    <div
      class="rounded-xl px-4 py-3 bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs sm:text-sm"
      data-testid="music-action-error"
      role="status"
    >
      {box.actionError}
    </div>
  {/if}

  {#if !rails}
    <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-5 gap-4" data-testid="music-loading" aria-live="polite">
      <span class="sr-only">Loading music…</span>
      {#each [0, 1, 2, 3, 4] as _}
        <div class="rounded-2xl border border-onyx-border/60 bg-onyx-surface p-3 space-y-3">
          <div class="aspect-square rounded-xl skeleton-pulse"></div>
          <div class="h-3 w-4/5 rounded skeleton-pulse"></div>
        </div>
      {/each}
    </div>
  {:else}
    <!-- Search results lead the page: a pasted playlist is what the person
         came to see, so it opens here — named, with its own cover and its
         download and watch actions — not after two full rails of other music. -->
    {#if query.text.trim() !== ''}
      <section class="flex flex-col gap-3" data-testid="music-search-results" aria-label="Music search results">
        {#if openedPlaylist}
          {@const opened = openedPlaylist}
          <div class="rounded-2xl bg-onyx-surface border border-onyx-border/80 p-4 flex items-start gap-4" data-testid="opened-playlist">
            {#if opened.cover}
              <img
                class="h-20 w-20 shrink-0 rounded-lg object-cover"
                data-testid="opened-playlist-cover"
                src={opened.cover}
                alt={`${opened.name} cover`}
              />
            {:else}
              <div
                class="h-20 w-20 shrink-0 rounded-lg bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
                data-testid="opened-playlist-cover-fallback"
                role="img"
                aria-label={`No artwork for ${opened.name}`}
              >
                <span class="text-2xl font-black text-slate-500/80">{initialsOf(opened.name)}</span>
              </div>
            {/if}
            <div class="min-w-0 flex-1 space-y-1.5">
              <h2 class="text-sm sm:text-base font-bold text-white truncate" data-testid="opened-playlist-name">{opened.name}</h2>
              <p class="text-[11px] text-slate-400" data-testid="opened-playlist-meta">
                {sourceLabel(opened.source)} · {opened.tracks?.length ?? 0} tracks{opened.complete === false ? ' · list still loading' : ''}
              </p>
              {#if box.downloading}
                <p class="text-[11px] text-indigo-300" role="status" data-testid="playlist-download-busy">
                  Downloading all tracks…
                </p>
              {:else}
                <div class="flex flex-wrap items-center gap-2 pt-0.5">
                  <button
                    class="rounded-lg px-3 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-xs font-semibold transition-colors cursor-pointer"
                    type="button"
                    data-testid="playlist-download-all"
                    aria-label={`Download all ${opened.name} tracks`}
                    onclick={() => void downloadAll()}
                  >
                    Download all
                  </button>
                  <button
                    class="rounded-lg px-3 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                    type="button"
                    data-testid="playlist-watch-from-header"
                    aria-label={`Watch ${opened.name}`}
                    onclick={() => void watchPlaylist(opened.url ?? '')}
                  >
                    Watch
                  </button>
                </div>
              {/if}
            </div>
          </div>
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
              {@const cover = Boolean(row.cover) && !box.brokenCovers[`s-${row.source_id}`]}
              {@const peek = box.previews[`${row.source}-${row.source_id || row.title}`]}
              <div class="flex h-full flex-col gap-1" data-testid="music-search-row" data-kind={'track'}>
                <div class="relative aspect-square w-full overflow-hidden rounded-xl border border-onyx-border/60">
                  {#if cover}
                    <img
                      class="w-full h-full object-cover poster-zoom"
                      data-testid="search-cover"
                      src={row.cover}
                      alt={`${row.title} cover`}
                      onerror={() => (box.brokenCovers = { ...box.brokenCovers, [`s-${row.source_id}`]: true })}
                    />
                  {:else}
                    <div
                      class="w-full h-full bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
                      data-testid="search-cover-fallback"
                      role="img"
                      aria-label={`No artwork for ${row.title}`}
                    >
                      <span class="text-2xl font-black tracking-wider text-slate-500/80">{initialsOf(row.title)}</span>
                    </div>
                  {/if}
                </div>
                <h3 class="text-xs sm:text-sm font-semibold text-white truncate">{row.title}</h3>
                <p class="text-[11px] text-slate-400 truncate">{row.artist} · {durationLabel(row.duration_ms)}</p>
                <div class="mt-auto flex flex-col gap-1" data-testid="search-track-actions">
                  <button
                    class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer"
                    type="button"
                    data-testid="search-track-download"
                    onclick={() => void downloadTrack(row)}
                  >
                    Download
                  </button>
                  <button
                    class="w-fit rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
                    type="button"
                    data-testid="search-track-preview"
                    aria-label={`Hear ${row.title} before downloading`}
                    onclick={() => void previewRow(row)}
                  >
                    Hear it
                  </button>
                  {#if peek?.url}
                    <audio
                      class="w-full h-8"
                      controls
                      preload="none"
                      src={peek.url}
                      data-testid="search-track-audio"
                      aria-label={`Preview of ${row.title}`}
                    ></audio>
                  {:else if peek}
                    <p class="text-[11px] text-slate-500" data-testid="preview-unavailable" role="status">
                      {peek.reason}
                    </p>
                  {/if}
                </div>
              </div>
            {/each}
          </div>
        {:else if searchError() === null}
          <p class="text-xs text-slate-500" data-testid="music-search-empty" role="status">
            No music matched “{query.text.trim()}”.
          </p>
        {/if}
      </section>
    {/if}
    <!-- Trending rail -->
    <section class="flex flex-col gap-3" data-testid="trending-rail" aria-label="Trending music">
      <h2 class="text-base sm:text-lg font-bold text-white">Trending</h2>

      {#if trendingError() !== null}
        <div
          class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
          data-testid="error-trending"
          role="status"
          aria-live="polite"
        >
          <span data-testid="error-trending-message">{trendingError()}</span>
          <button
            class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
            type="button"
            data-testid="retry-trending"
            onclick={retryTrending}
          >
            Retry trending
          </button>
        </div>
      {/if}

      {#if trendingRows.length > 0}
        <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5" data-testid="trending-grid">
          {#each trendingRows as row (String(row.source_id) || row.title)}
            {@const cover = Boolean(row.cover) && !box.brokenCovers[`t-${row.source_id}`]}
            {@const peek = box.previews[`${row.source}-${row.source_id || row.title}`]}
            <div class="group flex h-full flex-col gap-2" data-testid="trending-row" data-source={row.source}>
              <div class="relative aspect-square rounded-xl overflow-hidden border border-onyx-border/60">
                {#if cover}
                  <img
                    class="w-full h-full object-cover poster-zoom"
                    data-testid="track-cover"
                    src={row.cover}
                    alt={`${row.title} cover`}
                    onerror={() => (box.brokenCovers = { ...box.brokenCovers, [`t-${row.source_id}`]: true })}
                  />
                {:else}
                  <div
                    class="w-full h-full bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
                    data-testid="track-cover-fallback"
                    role="img"
                    aria-label={`No artwork for ${row.title}`}
                  >
                    <span class="text-2xl font-black tracking-wider text-slate-500/80">{initialsOf(row.title)}</span>
                  </div>
                {/if}
                <span
                  class="absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 text-[10px] font-mono text-slate-200"
                  data-testid="track-duration"
                >
                  {durationLabel(row.duration_ms)}
                </span>
              </div>
              <div class="space-y-0.5">
                <h3 class="text-xs sm:text-sm font-semibold text-white group-hover:text-indigo-300 transition-colors truncate" data-testid="track-title">
                  {row.title}
                </h3>
                <p class="text-[11px] text-slate-400 truncate" data-testid="track-artist">
                  {row.artist}{row.album ? ` · ${row.album}` : ''}
                </p>
              </div>
              <!-- The action row pins to the card bottom: a preview player in
                   one card used to stretch the grid row and leave the other
                   cards' buttons floating in the middle of empty space. -->
              <div class="mt-auto flex flex-col gap-1" data-testid="track-actions">
                <button
                  class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="track-download"
                  aria-label={`Download ${row.title}`}
                  onclick={() => void downloadTrack(row)}
                >
                  Download
                </button>
                <button
                  class="w-fit rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="track-preview"
                  aria-label={`Hear ${row.title} before downloading`}
                  title={`Play a short clip of the audio this row would download`}
                  onclick={() => void previewRow(row)}
                >
                  Hear it
                </button>
                {#if peek?.url}
                  <audio
                    class="w-full h-8"
                    controls
                    preload="none"
                    src={peek.url}
                    data-testid="track-audio"
                    aria-label={`Preview of ${row.title}`}
                  ></audio>
                {:else if peek}
                  <p class="text-[11px] text-slate-500" data-testid="preview-unavailable" role="status">
                    {peek.reason}
                  </p>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      {:else if trendingError() === null}
        <p class="text-xs text-slate-500" data-testid="trending-empty" role="status">Nothing trending right now.</p>
      {/if}
    </section>

    <!-- Curated playlists rail -->
    <section class="flex flex-col gap-3" data-testid="curated-rail" aria-label="Curated playlists">
      <h2 class="text-base sm:text-lg font-bold text-white">Curated Playlists</h2>

      {#if curatedError() !== null}
        <div
          class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
          data-testid="error-curated"
          role="status"
          aria-live="polite"
        >
          <span data-testid="error-curated-message">{curatedError()}</span>
          <button
            class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
            type="button"
            data-testid="retry-curated"
            onclick={retryCurated}
          >
            Retry playlists
          </button>
        </div>
      {/if}

      {#if curatedRows.length > 0}
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="curated-grid">
          {#each curatedRows as row (String(row.playlist_id) || row.name)}
            {@const cover = Boolean(row.cover) && !box.brokenCovers[`c-${row.playlist_id}`]}
            {@const peeked = box.peeks[row.playlist_id]}
            {@const watching = watchFor(row)}
            <div
              class="group rounded-2xl bg-onyx-surface border border-onyx-border/80 hover:border-indigo-500/80 transition-colors overflow-hidden flex flex-col gap-3 p-4"
              data-testid="curated-card"
              data-playlist-id={row.playlist_id}
              data-kind={row.kind}
            >
              <div class="flex items-start gap-3">
                {#if cover}
                  <img
                    class="h-16 w-16 shrink-0 rounded-lg object-cover poster-zoom"
                    data-testid="playlist-cover"
                    src={row.cover}
                    alt={`${row.name} cover`}
                    onerror={() => (box.brokenCovers = { ...box.brokenCovers, [`c-${row.playlist_id}`]: true })}
                  />
                {:else}
                  <div
                    class="h-16 w-16 shrink-0 rounded-lg bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
                    data-testid="playlist-cover-fallback"
                    role="img"
                    aria-label={`No artwork for ${row.name}`}
                  >
                    <span class="text-xl font-black text-slate-500/80">{initialsOf(row.name)}</span>
                  </div>
                {/if}
                <div class="min-w-0 space-y-1">
                  <h3 class="text-sm font-bold text-white group-hover:text-indigo-300 transition-colors truncate" data-testid="playlist-title">
                    {row.name}
                  </h3>
                  <p class="text-[11px] text-slate-400" data-testid="playlist-meta">
                    {sourceLabel(row.source)} · {row.tracks?.length ?? 0} tracks{row.complete === false
                      ? ' · list still loading'
                      : ''}
                  </p>
                  {#if watching}
                    <!-- The card that made a watch says so, with the counts the
                         watch has: without it a person adds the same playlist
                         again and meets a duplicate the list already answers. -->
                    <button
                      class="w-fit rounded-full px-2 py-0.5 bg-emerald-600/25 border border-emerald-500/40 text-emerald-200 text-[10px] font-semibold transition-colors cursor-pointer"
                      type="button"
                      data-testid="watched-badge"
                      aria-label={`${row.name} is watched: ${watching.done} of ${watching.track_count} tracks downloaded`}
                      title="Already watched: open the watch in Playlist watches"
                      onclick={() => navigate('/playlists')}
                    >
                      Watched · {watching.done}/{watching.track_count} downloaded{watching.enabled === 0
                        ? ' · paused'
                        : ''}
                    </button>
                  {/if}
                </div>
              </div>
              {#if peeked}
                <!-- The Preview action lists the playlist rather than counting
                     it: a number told nobody which version of a song they were
                     about to get, which is the question a card is for. -->
                <ul
                  class="flex flex-col gap-1 min-w-0"
                  data-testid="preview-list"
                  aria-label={`Tracks of ${row.name}`}
                >
                  {#each peeked as track (String(track.source_id) || track.title)}
                    <li class="flex items-center gap-2 min-w-0" data-testid="preview-track">
                      {#if track.cover}
                        <img
                          class="h-8 w-8 shrink-0 rounded object-cover"
                          data-testid="preview-cover"
                          src={track.cover}
                          alt={`${track.title} cover`}
                        />
                      {:else}
                        <span
                          class="h-8 w-8 shrink-0 rounded bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center text-[9px] font-black text-slate-500/80"
                          data-testid="preview-cover-fallback"
                          role="img"
                          aria-label={`No artwork for ${track.title}`}
                        >{initialsOf(track.title)}</span>
                      {/if}
                      <span class="min-w-0 flex-1 truncate text-[11px] text-slate-200">{track.title}</span>
                      <span class="text-[11px] text-slate-500 truncate shrink-0">
                        {track.artist}{track.duration_ms ? ` · ${durationLabel(track.duration_ms)}` : ''}
                      </span>
                    </li>
                  {/each}
                </ul>
              {/if}
              <div class="mt-auto flex items-center gap-2">
                <button
                  class="rounded-lg px-3 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-xs font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="playlist-watch"
                  aria-label={`Watch ${row.name}`}
                  onclick={() => void watchPlaylist(row.url ?? '')}
                >
                  Watch
                </button>
                <button
                  class="rounded-lg px-3 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="playlist-read"
                  aria-label={`Preview ${row.name}`}
                  title={`List this playlist's tracks, with their artwork`}
                  onclick={() => void peekPlaylist(row.url ?? '', row.playlist_id)}
                >
                  Preview
                </button>
              </div>
            </div>
          {/each}
        </div>
      {:else if curatedError() === null}
        <p class="text-xs text-slate-500" data-testid="curated-empty" role="status">No curated playlists came back.</p>
      {/if}
    </section>

  {/if}

  {#if Object.keys(status()).length > 0}
    <p class="text-[11px] text-slate-600" data-testid="music-sources">
      {#each Object.entries(status()) as [name, state] (name)}
        <span data-testid="source-state" data-source={name} data-state={state.status}>{name}: {state.status}</span>
      {/each}
    </p>
  {/if}
</div>
