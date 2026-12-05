<!-- Inline detail for a chart playlist or album. The card was only a pointer:
     this view reads the collection's own identity and paged track list, then
     offers per-track Download, Download all, and — for playlists only — an
     interval plus Monitor. Albums deliberately have no monitor action. -->
<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '../lib/api';
  import type { MusicPlaylistRow, MusicTrackRow } from '../lib/api';
  import { navigate } from '../lib/router.svelte';
  import { music as libraryMusic, refreshIfStale as refreshLibrary } from '../lib/stores/library.svelte';
  import { add as addWatch, watches } from '../lib/stores/playlists.svelte';
  import { pushToast } from '../lib/stores/ui.svelte';
  import MusicDiscoveryTrackRow from './MusicDiscoveryTrackRow.svelte';

  interface Props {
    collection: MusicPlaylistRow;
    kind: 'playlist' | 'album';
    /** A pasted link already carries its first page of tracks. */
    initialTracks?: MusicTrackRow[];
    initialComplete?: boolean;
    onBack: () => void;
  }
  let { collection, kind, initialTracks = [], initialComplete, onBack }: Props = $props();

  const view = $state({
    // These are the values the detail opened with; later reads come from the
    // explicit playlist read below, not from prop changes.
    tracks: untrack(() => [...initialTracks]) as MusicTrackRow[],
    complete: untrack(() => initialComplete ?? collection.complete !== false),
    readLoading: false,
    readError: null as string | null,
    downloading: false,
    monitoring: false,
    interval: 1440,
    downloadSummary: null as string | null,
    monitorSummary: null as string | null,
    brokenCover: false,
  });

  const watching = $derived(
    watches().find(
      (row) =>
        row.ref === collection.playlist_id ||
        (Boolean(collection.url) && row.url === collection.url),
    ),
  );

  // Match against already-owned library tracks so rows show In Library instead
  // of a redundant Download button.
  const normKey = (artist: string, title: string): string =>
    `${artist.trim().toLowerCase()}|${title.trim().toLowerCase()}`;

  const ownedKeys = $derived.by(() => {
    const keys = new Set<string>();
    for (const song of libraryMusic()) {
      if (song.source && song.source_id) keys.add(`id:${song.source}:${song.source_id}`);
      if (song.title) keys.add(`txt:${normKey(song.artist || '', song.title)}`);
    }
    return keys;
  });

  function isTrackOwned(track: MusicTrackRow): boolean {
    if (track.source && track.source_id && ownedKeys.has(`id:${track.source}:${track.source_id}`)) {
      return true;
    }
    return Boolean(track.title) && ownedKeys.has(`txt:${normKey(track.artist || '', track.title)}`);
  }

  $effect(() => {
    void refreshLibrary(60_000).catch(() => undefined);
  });

  function describe(failure: unknown): string {
    return failure instanceof Error ? failure.message : String(failure);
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

  $effect(() => {
    const url = collection.url;
    if (!url) return;
    let cancelled = false;
    view.readLoading = true;
    view.readError = null;
    api
      .musicPlaylist(url)
      .then((payload) => {
        if (cancelled) return;
        view.tracks = payload.tracks ?? [];
        view.complete = payload.playlist?.complete !== false;
        view.readLoading = false;
      })
      .catch((failure: unknown) => {
        if (cancelled) return;
        view.readError = describe(failure);
        view.readLoading = false;
      });
    return () => {
      cancelled = true;
    };
  });

  async function downloadAll(): Promise<void> {
    if (!collection.url || view.downloading) return;
    view.downloading = true;
    view.downloadSummary = null;
    try {
      const result = await api.musicPlaylistDownload(collection.url);
      const name = result.playlist?.name ?? collection.name;
      if (result.status === 'started') {
        view.downloadSummary = `Started downloading ${name} — track progress in Queue`;
        pushToast({ message: view.downloadSummary, kind: 'info' });
      } else if ((result.failed ?? 0) > 0) {
        const downloaded = result.downloaded ?? 0;
        const failed = result.failed ?? 0;
        const details = (result.results ?? [])
          .filter((row) => row.status === 'failed')
          .map((row) => `${row.title}: ${row.reason ?? 'failed'}`)
          .join('; ');
        view.downloadSummary = `${downloaded} of ${downloaded + failed} tracks downloaded; ${failed} failed.${details ? ` ${details}` : ''}`;
        pushToast({
          message: `${name}: ${downloaded} of ${downloaded + failed} tracks downloaded, ${failed} failed`,
          kind: 'error',
        });
      } else {
        view.downloadSummary = `All ${result.downloaded ?? 0} tracks of ${name} are in the music library`;
        pushToast({ message: view.downloadSummary, kind: 'info' });
      }
    } catch (failure) {
      view.downloadSummary = describe(failure);
      pushToast({ message: view.downloadSummary, kind: 'error' });
    } finally {
      view.downloading = false;
    }
  }

  async function monitor(): Promise<void> {
    if (kind !== 'playlist' || !collection.url || view.monitoring) return;
    view.monitoring = true;
    view.monitorSummary = null;
    try {
      const outcome = await addWatch(collection.url, Number(view.interval));
      if (outcome.ok) {
        view.monitorSummary = `Watching ${outcome.watch?.name ?? collection.name} every ${view.interval} minutes`;
        pushToast({ message: outcome.message, kind: 'info' });
      } else if (outcome.watch) {
        // An existing watch is a fact about this collection, not a failed
        // action: report the row that was reused instead of silently doing
        // nothing.
        view.monitorSummary = `Already watched: ${outcome.watch.name} · ${outcome.watch.done} of ${outcome.watch.track_count} tracks downloaded`;
        pushToast({ message: view.monitorSummary, kind: 'info' });
      } else {
        view.monitorSummary = outcome.message;
        pushToast({ message: outcome.message, kind: 'error' });
      }
    } finally {
      view.monitoring = false;
    }
  }
</script>

<section class="rounded-2xl bg-onyx-surface/80 border border-indigo-500/35 p-4 flex flex-col gap-4" data-testid="collection-detail" data-kind={kind}>
  <div class="flex flex-wrap items-center justify-between gap-3">
    <button
      class="rounded-lg px-3 py-1.5 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
      type="button"
      data-testid="collection-back"
      onclick={onBack}
    >
      ← Back
    </button>
    <span class="text-[11px] text-slate-400">{kind === 'playlist' ? 'Playlist' : 'Album'}</span>
  </div>

  <div class="flex items-start gap-4">
    {#if collection.cover && !view.brokenCover}
      <img
        class="h-24 w-24 shrink-0 rounded-xl object-cover"
        data-testid="collection-detail-cover"
        src={collection.cover}
        alt={`${collection.name} cover`}
        onerror={() => (view.brokenCover = true)}
      />
    {:else}
      <div
        class="h-24 w-24 shrink-0 rounded-xl bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
        data-testid="collection-detail-cover-fallback"
        role="img"
        aria-label={`No artwork for ${collection.name}`}
      >
        <span class="text-2xl font-black text-slate-500/80">{initialsOf(collection.name)}</span>
      </div>
    {/if}
    <div class="min-w-0 flex-1 space-y-1.5">
      <h2 class="text-lg font-bold text-white truncate" data-testid="collection-detail-name">{collection.name}</h2>
      <p class="text-[11px] text-slate-400" data-testid="collection-detail-meta">
        {sourceLabel(collection.source)} · {view.tracks.length} tracks
      </p>
      {#if watching}
        <button
          class="w-fit rounded-full px-2 py-0.5 bg-emerald-600/25 border border-emerald-500/40 text-emerald-200 text-[10px] font-semibold cursor-pointer"
          type="button"
          data-testid="watched-badge"
          aria-label={`${collection.name} is watched: ${watching.done} of ${watching.track_count} tracks downloaded`}
          onclick={() => navigate('/playlists')}
        >
          Watched · {watching.done}/{watching.track_count} downloaded{watching.enabled === 0 ? ' · paused' : ''}
        </button>
      {/if}
    </div>
  </div>

  {#if view.readLoading}
    <p class="text-[11px] text-indigo-300" data-testid="collection-read-busy" role="status">Reading this collection’s tracks…</p>
  {/if}
  {#if view.readError !== null}
    <div
      class="rounded-xl px-3 py-2 bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs"
      data-testid="collection-read-error"
      role="status"
    >
      Track list could not be read: {view.readError}. Download all is unavailable until the read works.
    </div>
  {/if}
  {#if view.complete === false}
    <div
      class="rounded-xl px-3 py-2 bg-amber-950/40 border border-amber-700/50 text-amber-200 text-xs"
      data-testid="collection-incomplete"
      role="status"
    >
      Incomplete read: only {view.tracks.length} track(s) were returned, so other tracks may be missing. Download all covers only the tracks listed here.
    </div>
  {/if}

  <div class="flex flex-wrap items-center gap-2">
    <button
      class="rounded-lg px-3 py-1.5 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
      type="button"
      data-testid="collection-download-all"
      aria-label={`Download all ${collection.name} tracks`}
      disabled={view.downloading || view.readError !== null}
      onclick={() => void downloadAll()}
    >
      Download all
    </button>
    {#if view.downloading}
      <span class="text-[11px] text-indigo-300" data-testid="collection-download-busy" role="status">
        Downloading all tracks…
      </span>
    {/if}

    {#if kind === 'playlist'}
      <label class="flex items-center gap-2 text-[11px] text-slate-400" for="collection-interval">
        Check every
        <select
          id="collection-interval"
          class="rounded-lg bg-onyx-obsidian border border-onyx-border px-2 py-1 text-[11px] text-slate-200"
          data-testid="collection-interval"
          bind:value={view.interval}
        >
          <option value={60}>Hourly</option>
          <option value={360}>Every 6 hours</option>
          <option value={720}>Every 12 hours</option>
          <option value={1440}>Daily</option>
          <option value={10080}>Weekly</option>
        </select>
      </label>
      <button
        class="rounded-lg px-3 py-1.5 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        type="button"
        data-testid="collection-monitor"
        aria-label={`Monitor ${collection.name}`}
        disabled={view.monitoring}
        onclick={() => void monitor()}
      >
        Monitor
      </button>
      {#if view.monitoring}
        <span class="text-[11px] text-indigo-300" data-testid="collection-monitor-busy" role="status">
          Adding watch…
        </span>
      {/if}
    {/if}
  </div>

  {#if view.downloadSummary}
    <p class="text-[11px] text-slate-300" data-testid="collection-download-result" role="status">{view.downloadSummary}</p>
  {/if}
  {#if view.monitorSummary}
    <p class="text-[11px] text-slate-300" data-testid="collection-monitor-result" role="status">{view.monitorSummary}</p>
  {/if}

  <div class="flex flex-col gap-3" data-testid="collection-tracks" aria-label={`Tracks of ${collection.name}`}>
    <p class="text-xs font-semibold text-slate-300" data-testid="collection-track-count">
      {view.tracks.length} track(s) listed in chart order
    </p>
    <div class="overflow-x-auto">
      <table class="w-full border-collapse" data-testid="collection-track-table" aria-label={`Tracks of ${collection.name}`}>
        <thead>
          <tr class="border-b border-onyx-border text-left" data-testid="collection-track-columns">
            <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">#</th>
            <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Title</th>
            <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Album</th>
            <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Time</th>
            <th class="py-2" aria-label="Actions"></th>
          </tr>
        </thead>
        <tbody class="divide-y divide-onyx-border/60">
          {#each view.tracks as track, i (`${track.source}:${track.source_id}:${track.title}:${i}`)}
            <MusicDiscoveryTrackRow {track} index={track.order ?? i + 1} owned={isTrackOwned(track)} />
          {/each}
        </tbody>
      </table>
    </div>
  </div>
</section>
