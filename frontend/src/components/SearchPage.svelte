<!-- /search?q= unified search view: queries Movies, TV Shows and Music in parallel
     with grouped filter tabs, responsive poster grids, and per-source error
     resilience. -->
<script lang="ts">
  import PosterCard from './PosterCard.svelte';
  import { api } from '../lib/api';
  import type { MediaItem, MusicPlaylistRow, MusicSearchPayload, MusicTrackRow } from '../lib/api';
  import { navigate, route } from '../lib/router.svelte';
  import { perform, errors, movies, music, retryMovies, retryMusic, retryTv, tv } from '../lib/stores/search.svelte';
  import { add as addWatch } from '../lib/stores/playlists.svelte';
  import { findMovie, findShow } from '../lib/stores/library.svelte';
  import { pushToast } from '../lib/stores/ui.svelte';
  import MusicCollectionDetail from './MusicCollectionDetail.svelte';

  const match = $derived(route());
  const query = $derived(match?.view === 'search' ? match.params.q ?? '' : '');

  let searching = $state(false);

  // The music tab's own read: the flattened store rows carry no source url or
  // album_id, but Get album, Watch and an artwork-preserving single download
  // all need the raw payload the music search answered with.
  const musicBox = $state({
    payload: null as MusicSearchPayload | null,
    busy: {} as Record<string, boolean>,
  });

  // Plain module-scope guard mirroring the store's attemptedQuery: dev mode
  // re-runs effects to validate reactivity, and this tab's raw read must not
  // double-request the music source for a query it already loaded.
  let musicQueryLoaded: string | null = null;

  $effect(() => {
    if (query) {
      searching = true;
      void perform(query).finally(() => {
        searching = false;
      });
      if (musicQueryLoaded !== query) {
        musicQueryLoaded = query;
        void loadMusic(query);
      }
    } else {
      searching = false;
      musicQueryLoaded = null;
      musicBox.payload = null;
    }
  });

  const filter = $state({ tab: 'All' as 'All' | 'Movies' | 'TV Shows' | 'Music' });

  const results = $derived(errors());
  const movieRows = $derived(movies());
  const tvRows = $derived(tv());
  const musicRows = $derived(music());
  const showMovies = $derived(filter.tab === 'All' || filter.tab === 'Movies');
  const showTv = $derived(filter.tab === 'All' || filter.tab === 'TV Shows');
  const showMusic = $derived(filter.tab === 'All' || filter.tab === 'Music');
  const rowCount = $derived(
    (showMovies ? movieRows.length : 0) + (showTv ? tvRows.length : 0) + (showMusic ? musicRows.length : 0),
  );

  const musicTracks = $derived(musicBox.payload?.tracks ?? []);
  const musicAlbums = $derived(musicBox.payload?.albums ?? []);
  const musicPlaylists = $derived(musicBox.payload?.playlists ?? []);
  // A pasted link resolves to a playlist payload: it renders in the shared
  // track table instead of a pile of unlabeled rows.
  const openedCollection = $derived(
    musicBox.payload?.mode === 'link' ? (musicBox.payload?.playlist ?? null) : null,
  );

  function describe(failure: unknown): string {
    return failure instanceof Error ? failure.message : String(failure);
  }

  function trackKey(row: MusicTrackRow): string {
    return `track:${row.source}:${row.source_id}:${row.title}`;
  }

  function albumKey(card: MusicPlaylistRow): string {
    return `album:${card.source}:${card.playlist_id}:${card.name}`;
  }

  function playlistKey(card: MusicPlaylistRow): string {
    return `playlist:${card.source}:${card.playlist_id}:${card.name}`;
  }

  async function loadMusic(text: string): Promise<void> {
    if (!text) {
      musicBox.payload = null;
      return;
    }
    try {
      musicBox.payload = await api.searchMusic(text);
    } catch {
      // The store's per-source error panel already reports this failure.
      musicBox.payload = null;
    }
  }

  // The music retry re-requests the store's rows and then re-reads this
  // tab's own payload, so a recovered source fills both at once. The guard is
  // cleared first: a retry re-reads even when the query text is unchanged.
  async function retryMusicSource(): Promise<void> {
    musicQueryLoaded = null;
    await retryMusic();
    if (query) {
      musicQueryLoaded = query;
      await loadMusic(query);
    }
  }

  // Downloading a music row is the music path (yt-dlp), not the queue: the
  // row carries its own source id, cover and album id, so the backend names
  // the exact recording the row listed and the file keeps its artwork.
  async function downloadMusic(row: MusicTrackRow): Promise<void> {
    const key = trackKey(row);
    if (musicBox.busy[key]) return;
    musicBox.busy[key] = true;
    try {
      const result = await api.musicTrack({
        artist: row.artist,
        title: row.title,
        album: row.album,
        duration_ms: row.duration_ms,
        track_number: row.track_number ?? null,
        source: row.source,
        source_id: row.source_id,
        cover: row.cover,
        album_id: row.album_id,
      });
      pushToast({
        message:
          result.status === 'downloaded'
            ? `${row.artist} - ${row.title} is in the music library`
            : result.reason || 'no matching audio',
        kind: result.status === 'downloaded' ? 'info' : 'error',
      });
    } catch (failure) {
      pushToast({ message: describe(failure), kind: 'error' });
    } finally {
      musicBox.busy[key] = false;
    }
  }

  // Get album: the whole album in one batched download, reported per track.
  async function getAlbum(card: MusicPlaylistRow): Promise<void> {
    const key = albumKey(card);
    if (!card.url || musicBox.busy[key]) return;
    musicBox.busy[key] = true;
    try {
      const result = await api.musicPlaylistDownload(card.url);
      const name = result.playlist?.name ?? card.name;
      if (result.failed > 0) {
        pushToast({
          message: `${name}: ${result.downloaded} of ${result.downloaded + result.failed} tracks downloaded, ${result.failed} failed`,
          kind: 'error',
        });
      } else {
        pushToast({
          message: `All ${result.downloaded} tracks of ${name} are in the music library`,
          kind: 'info',
        });
      }
    } catch (failure) {
      pushToast({ message: describe(failure), kind: 'error' });
    } finally {
      musicBox.busy[key] = false;
    }
  }

  // Watch: the playlist watch store owns the add, so an already-watched 409
  // surfaces as a toast naming the existing watch instead of a crash.
  async function watchPlaylist(card: MusicPlaylistRow): Promise<void> {
    const key = playlistKey(card);
    if (!card.url || musicBox.busy[key]) return;
    musicBox.busy[key] = true;
    try {
      const outcome = await addWatch(card.url);
      pushToast({ message: outcome.message, kind: outcome.ok ? 'info' : 'error' });
    } finally {
      musicBox.busy[key] = false;
    }
  }

  function moviePillId(row: MediaItem): string | null {
    const id = row.imdb_id ?? row.id;
    if (id === undefined || id === '') return null;
    return findMovie(String(id)) ? String(id) : null;
  }

  function showPillId(row: MediaItem): string | null {
    const id = row.tmdb_id ?? row.id;
    if (id === undefined || id === '') return null;
    const numeric = Number(id);
    if (Number.isNaN(numeric)) return null;
    return findShow(numeric) ? String(id) : null;
  }
</script>

<div class="flex flex-col gap-6" data-testid="search-page" data-query={query}>
  <!-- Header -->
  <div>
    <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight" data-testid="search-heading">
      {query ? `Search “${query}”` : 'Search'}
    </h1>
    <p class="mt-1 text-xs sm:text-sm text-slate-400">
      Searching IMDb movies, TVMaze series and keyless music sources in parallel
    </p>
  </div>

  <!-- Segmented filter tabs -->
  <div class="inline-flex flex-wrap items-center gap-2 p-1 rounded-xl bg-onyx-surface border border-onyx-border w-fit" data-testid="search-tabs">
    <button
      class="rounded-lg px-3.5 py-1.5 text-xs font-semibold transition-colors cursor-pointer {filter.tab === 'All'
        ? 'bg-indigo-600 text-white shadow-sm'
        : 'text-slate-400 hover:text-white'}"
      type="button"
      data-testid="tab-all"
      data-active={filter.tab === 'All'}
      onclick={() => (filter.tab = 'All')}
    >
      All <span class="ml-1 opacity-75 font-mono">({movieRows.length + tvRows.length + musicRows.length})</span>
    </button>
    <button
      class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition-colors cursor-pointer {filter.tab === 'Movies'
        ? 'bg-indigo-600 text-white shadow-sm'
        : 'text-slate-400 hover:text-white'}"
      type="button"
      data-testid="tab-movies"
      data-active={filter.tab === 'Movies'}
      onclick={() => (filter.tab = 'Movies')}
    >
      <span>Movies</span>
      <span
        class="rounded-full px-1.5 py-0.5 text-[10px] font-mono {filter.tab === 'Movies'
          ? 'bg-white/20 text-white'
          : 'bg-onyx-raised text-slate-300'}"
        data-testid="badge-movies"
        data-count={movieRows.length}
      >{String(movieRows.length)}</span>
    </button>
    <button
      class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition-colors cursor-pointer {filter.tab === 'TV Shows'
        ? 'bg-indigo-600 text-white shadow-sm'
        : 'text-slate-400 hover:text-white'}"
      type="button"
      data-testid="tab-tv"
      data-active={filter.tab === 'TV Shows'}
      onclick={() => (filter.tab = 'TV Shows')}
    >
      <span>TV Shows</span>
      <span
        class="rounded-full px-1.5 py-0.5 text-[10px] font-mono {filter.tab === 'TV Shows'
          ? 'bg-white/20 text-white'
          : 'bg-onyx-raised text-slate-300'}"
        data-testid="badge-tv"
        data-count={tvRows.length}
      >{String(tvRows.length)}</span>
    </button>
    <button
      class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition-colors cursor-pointer {filter.tab === 'Music'
        ? 'bg-indigo-600 text-white shadow-sm'
        : 'text-slate-400 hover:text-white'}"
      type="button"
      data-testid="tab-music"
      data-active={filter.tab === 'Music'}
      onclick={() => (filter.tab = 'Music')}
    >
      <span>Music</span>
      <span
        class="rounded-full px-1.5 py-0.5 text-[10px] font-mono {filter.tab === 'Music'
          ? 'bg-white/20 text-white'
          : 'bg-onyx-raised text-slate-300'}"
        data-testid="badge-music"
        data-count={musicRows.length}
      >{String(musicRows.length)}</span>
    </button>
  </div>

  <!-- Per-source partial error cards -->
  {#if showMovies && results.movies !== null}
    <div
      class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
      data-testid="error-movies"
      role="status"
      aria-live="polite"
    >
      <span data-testid="error-movies-message">{results.movies}</span>
      <button
        class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
        type="button"
        data-testid="retry-movies"
        onclick={retryMovies}
      >
        Retry movies
      </button>
    </div>
  {/if}
  {#if showTv && results.tv !== null}
    <div
      class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
      data-testid="error-tv"
      role="status"
      aria-live="polite"
    >
      <span data-testid="error-tv-message">{results.tv}</span>
      <button
        class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
        type="button"
        data-testid="retry-tv"
        onclick={retryTv}
      >
        Retry TV
      </button>
    </div>
  {/if}
  {#if showMusic && results.music !== null}
    <div
      class="rounded-xl px-4 py-3 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs sm:text-sm flex items-center justify-between gap-3"
      data-testid="error-music"
      role="status"
      aria-live="polite"
    >
      <span data-testid="error-music-message">{results.music}</span>
      <button
        class="rounded-lg px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 text-xs font-semibold cursor-pointer shrink-0"
        type="button"
        data-testid="retry-music"
        onclick={() => void retryMusicSource()}
      >
        Retry music
      </button>
    </div>
  {/if}

  <!-- Loading skeletons -->
  {#if searching && rowCount === 0}
    <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5" aria-busy="true">
      {#each [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] as _}
        <div class="space-y-2">
          <div class="aspect-[2/3] rounded-xl skeleton-pulse"></div>
          <div class="h-3.5 w-4/5 rounded skeleton-pulse"></div>
        </div>
      {/each}
    </div>
  {/if}

  <!-- Movies section -->
  {#if showMovies && movieRows.length > 0}
    <section class="flex flex-col gap-3.5" data-testid="rows-movies" aria-label="Movie results">
      <h2 class="text-base sm:text-lg font-bold text-white">Movies</h2>
      <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5">
        {#each movieRows as row, i (`${row.imdb_id ?? row.id ?? row.title ?? ''}:${i}`)}
          <div class="relative flex flex-col gap-1.5" data-testid="search-row" data-kind="movie">
            <PosterCard item={row} kind={'movie'} fluid={true} />
            {#if moviePillId(row) !== null}
              <span
                class="w-fit inline-flex items-center gap-1 rounded-md bg-emerald-500/15 border border-emerald-500/35 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-emerald-300"
                data-testid="availability-pill"
                data-id={moviePillId(row) ?? ''}
              >
                In Library
              </span>
            {/if}
          </div>
        {/each}
      </div>
    </section>
  {/if}

  <!-- TV Shows section -->
  {#if showTv && tvRows.length > 0}
    <section class="flex flex-col gap-3.5" data-testid="rows-tv" aria-label="TV show results">
      <h2 class="text-base sm:text-lg font-bold text-white">TV Shows</h2>
      <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5">
        {#each tvRows as row, i (`${row.tmdb_id ?? row.id ?? row.title ?? ''}:${i}`)}
          <div class="relative flex flex-col gap-1.5" data-testid="search-row" data-kind="tv">
            <PosterCard item={row} kind={'tv'} fluid={true} />
            {#if showPillId(row) !== null}
              <span
                class="w-fit inline-flex items-center gap-1 rounded-md bg-emerald-500/15 border border-emerald-500/35 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-emerald-300"
                data-testid="availability-pill"
                data-id={showPillId(row) ?? ''}
              >
                In Library
              </span>
            {/if}
          </div>
        {/each}
      </div>
    </section>
  {/if}

  <!-- Music section: typed rows, so a song never shares a grid with a film -->
  {#if showMusic && (musicRows.length > 0 || openedCollection !== null)}
    <section class="flex flex-col gap-3.5" data-testid="rows-music" aria-label="Music results">
      <h2 class="text-base sm:text-lg font-bold text-white">Music</h2>
      {#if openedCollection}
        {@const opened = openedCollection}
        <!-- The query was a paste, not a title: the opened collection renders
             in the shared track table with its own Download all and per-track
             actions, the same layout /music and /library use. -->
        <div class="flex flex-wrap items-center gap-3" data-testid="music-opened">
          <p class="text-xs text-slate-400">
            Opened <span class="font-semibold text-indigo-300">{opened.name}</span>
          </p>
        </div>
        <MusicCollectionDetail
          collection={opened}
          kind={opened.kind === 'album' ? 'album' : 'playlist'}
          initialTracks={opened.tracks}
          initialComplete={opened.complete}
          onBack={() => navigate('/search')}
        />
      {:else}
        <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5">
          {#each musicTracks as row, i (`${row.source}:${row.source_id}:${row.title}:${i}`)}
            <div class="relative flex flex-col gap-1.5" data-testid="search-row" data-kind="music">
              <div class="flex flex-col gap-1">
                {#if row.cover}
                  <img
                    class="aspect-square w-full rounded-xl object-cover poster-zoom"
                    data-testid="music-cover"
                    src={row.cover}
                    alt={`${row.title} cover`}
                  />
                {:else}
                  <div
                    class="aspect-square w-full rounded-xl bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70"
                    data-testid="music-cover-fallback"
                    role="img"
                    aria-label={`No artwork for ${row.title}`}
                  ></div>
                {/if}
                <h3 class="text-xs sm:text-sm font-semibold text-white truncate" data-testid="music-title">
                  {row.title}
                </h3>
                <p class="text-[11px] text-slate-400 truncate" data-testid="music-artist">
                  {row.artist}{row.album ? ` · ${row.album}` : ''}
                </p>
              </div>
              <button
                class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                type="button"
                data-testid="music-download"
                aria-label={`Download ${row.title}`}
                disabled={musicBox.busy[trackKey(row)]}
                onclick={() => void downloadMusic(row)}
              >
                {musicBox.busy[trackKey(row)] ? 'Downloading...' : 'Download'}
              </button>
            </div>
          {/each}
          {#each musicAlbums as card, i (`album:${card.source}:${card.playlist_id}:${card.name}:${i}`)}
            <div class="relative flex flex-col gap-1.5" data-testid="search-row" data-kind="music">
              <div class="flex flex-col gap-1">
                {#if card.cover}
                  <img
                    class="aspect-square w-full rounded-xl object-cover poster-zoom"
                    data-testid="music-cover"
                    src={card.cover}
                    alt={`${card.name} cover`}
                  />
                {:else}
                  <div
                    class="aspect-square w-full rounded-xl bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70"
                    data-testid="music-cover-fallback"
                    role="img"
                    aria-label={`No artwork for ${card.name}`}
                  ></div>
                {/if}
                <h3 class="text-xs sm:text-sm font-semibold text-white truncate" data-testid="music-title">
                  {card.name}
                </h3>
                <p class="text-[11px] text-slate-400 truncate" data-testid="music-artist">Album</p>
              </div>
              <button
                class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                type="button"
                data-testid="music-download"
                aria-label={`Get album ${card.name}`}
                disabled={musicBox.busy[albumKey(card)]}
                onclick={() => void getAlbum(card)}
              >
                {musicBox.busy[albumKey(card)] ? 'Getting...' : 'Get album'}
              </button>
            </div>
          {/each}
          {#each musicPlaylists as card, i (`playlist:${card.source}:${card.playlist_id}:${card.name}:${i}`)}
            <div class="relative flex flex-col gap-1.5" data-testid="search-row" data-kind="music">
              <div class="flex flex-col gap-1">
                {#if card.cover}
                  <img
                    class="aspect-square w-full rounded-xl object-cover poster-zoom"
                    data-testid="music-cover"
                    src={card.cover}
                    alt={`${card.name} cover`}
                  />
                {:else}
                  <div
                    class="aspect-square w-full rounded-xl bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70"
                    data-testid="music-cover-fallback"
                    role="img"
                    aria-label={`No artwork for ${card.name}`}
                  ></div>
                {/if}
                <h3 class="text-xs sm:text-sm font-semibold text-white truncate" data-testid="music-title">
                  {card.name}
                </h3>
                <p class="text-[11px] text-slate-400 truncate" data-testid="music-artist">Playlist</p>
              </div>
              <button
                class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                type="button"
                data-testid="music-download"
                aria-label={`Watch ${card.name}`}
                disabled={musicBox.busy[playlistKey(card)]}
                onclick={() => void watchPlaylist(card)}
              >
                {musicBox.busy[playlistKey(card)] ? 'Watching...' : 'Watch'}
              </button>
            </div>
          {/each}
        </div>
      {/if}
    </section>
  {/if}

  {#if !searching && rowCount === 0}
    <div
      class="rounded-2xl py-16 px-6 bg-onyx-surface/70 border border-onyx-border text-center text-sm text-slate-400"
      data-testid="search-empty"
      role="status"
      aria-live="polite"
    >
      <span data-testid="search-empty-message">
        {query ? `No results for “${query}”. Check the spelling or try a different title.` : 'Use the search bar at the top of the screen or press Ctrl+K to search.'}
      </span>
    </div>
  {/if}
</div>
