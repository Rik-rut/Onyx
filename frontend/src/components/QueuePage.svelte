<!-- Transfer queue view (/queue): live header summary, an All / Torrents /
     Music view switcher, magnet ingestion + manual import controls, torrent
     status filter pills (All / Active / Seeding / Paused), real progress
     bars, priority/pause/resume controls, and confirmed delete. Music jobs
     group by collection with cover art, exact progress, music status
     filters (All / Active / Acquired / Failed), retry, view-only clear, and
     Open in Library links; daemon-only controls never appear on music. -->
<script lang="ts">
  import { api, ApiError, formatBytes, formatEta, formatSpeed } from '../lib/api';
  import { episodeLabel, groupTorrents } from '../lib/queue-groups';
  import type { TorrentGroup } from '../lib/queue-groups';
  import { navigate, pathFor } from '../lib/router.svelte';
  import {
    backendDown,
    openSocket,
    refreshFromRest,
    retryDelayMs,
    retryNow,
    statusGroup,
    torrents,
    music,
    musicCollections,
    musicInFlight,
    musicTotal,
    totalDownloadRate,
    totalUploadRate,
    wsConnected,
  } from '../lib/stores/queue.svelte';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';
  import type { MusicQueueCollection, MusicQueueRow, QueueItem } from '../lib/api';

  interface QueueRow extends QueueItem {
    seeds?: number | null;
    created_at?: number | null;
    uploaded?: number | null;
    imdb_id?: string | null;
    tmdb_id?: number | null;
  }

  type FilterKey = 'all' | 'active' | 'seeding' | 'paused';

  const FILTERS: Array<{ key: FilterKey; label: string }> = [
    { key: 'all', label: 'All' },
    { key: 'active', label: 'Active' },
    { key: 'seeding', label: 'Seeding' },
    { key: 'paused', label: 'Paused' },
  ];

  let activeFilter = $state<FilterKey>('all');
  let queueSearch = $state('');
  let collapsedGroups = $state<Record<string, boolean>>({});
  let groupActionBusy = $state<string | null>(null);
  let magnet = $state('');
  let importing = $state(false);
  let addingMagnet = $state(false);

  const rows = $derived(torrents().map((item) => item as QueueRow));
  const statusRows = $derived(
    activeFilter === 'all' ? rows : rows.filter((row) => statusGroup(row) === activeFilter),
  );
  const visibleRows = $derived.by(() => {
    const needle = queueSearch.trim().toLowerCase();
    if (!needle) return statusRows;
    return statusRows.filter(
      (row) =>
        row.name.toLowerCase().includes(needle) ||
        (row.group_title ?? '').toLowerCase().includes(needle),
    );
  });
  const torrentGroups = $derived(groupTorrents(visibleRows));
  const allGroupsExpanded = $derived(
    torrentGroups.length > 0 && torrentGroups.every((group) => !collapsedGroups[group.key]),
  );

  function toggleAllGroups(): void {
    const shouldCollapse = allGroupsExpanded;
    const next: Record<string, boolean> = {};
    for (const group of torrentGroups) {
      if (shouldCollapse) next[group.key] = true;
    }
    collapsedGroups = next;
  }

  function onGroupToggle(key: string, event: Event): void {
    const details = event.currentTarget as HTMLDetailsElement;
    if (details.open) {
      if (collapsedGroups[key]) {
        const next = { ...collapsedGroups };
        delete next[key];
        collapsedGroups = next;
      }
    } else if (!collapsedGroups[key]) {
      collapsedGroups = { ...collapsedGroups, [key]: true };
    }
  }

  function groupLink(group: TorrentGroup<QueueRow>): string | null {
    if (group.imdbId) return pathFor('movie', { imdbId: group.imdbId });
    if (group.tmdbId != null) return pathFor('tvshow', { showId: String(group.tmdbId) });
    return null;
  }

  function openGroupTarget(group: TorrentGroup<QueueRow>, event: MouseEvent): void {
    const href = groupLink(group);
    if (!href) return;
    event.preventDefault();
    event.stopPropagation();
    navigate(href);
  }

  async function actOnGroup(
    group: TorrentGroup<QueueRow>,
    action: 'pause' | 'resume',
    event: MouseEvent,
  ): Promise<void> {
    event.preventDefault();
    event.stopPropagation();
    if (groupActionBusy !== null) return;
    const targets =
      action === 'resume'
        ? group.rows.filter((row) => statusGroup(row) === 'paused')
        : group.rows.filter((row) => statusGroup(row) !== 'paused');
    if (targets.length === 0) return;
    groupActionBusy = `${group.key}:${action}`;
    try {
      await Promise.all(targets.map((row) => api.queueAction(row.id, action)));
      await refreshFromRest();
      pushToast({
        message: `${action === 'resume' ? 'Resumed' : 'Paused'} ${targets.length} item${targets.length === 1 ? '' : 's'} for ${group.title}`,
        kind: 'info',
      });
    } catch (failure) {
      pushToast({
        message: `Group ${action} failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      groupActionBusy = null;
    }
  }
  // The music group is a second data source on the same page: its rows
  // bypass the status pills, because a track is neither active, seeding nor
  // paused in the daemon's sense.
  const musicRows = $derived(music());
  const wsLive = $derived(wsConnected());
  const hasMusicActivity = $derived(musicRows.length > 0 || musicTotal() > 0);
  const overallProgress = $derived.by(() => {
    if (rows.length > 0) {
      return Math.round(rows.reduce((sum, row) => sum + row.progress, 0) / rows.length);
    }
    const cols = musicCollections();
    if (cols.length > 0) {
      const total = cols.reduce((sum, col) => sum + col.total, 0);
      const done = cols.reduce((sum, col) => sum + col.done, 0);
      return total > 0 ? Math.round((done / total) * 100) : 0;
    }
    if (musicRows.length > 0) {
      const done = musicRows.filter((row) => musicStateGroup(row.state) === 'acquired').length;
      return Math.round((done / musicRows.length) * 100);
    }
    return 0;
  });

  const counts = $derived({
    all: rows.length,
    active: rows.filter((row) => statusGroup(row) === 'active').length,
    seeding: rows.filter((row) => statusGroup(row) === 'seeding').length,
    paused: rows.filter((row) => statusGroup(row) === 'paused').length,
  });

  // Top-level view switcher: All keeps both sources on one page; Torrents
  // and Music focus a single source each.
  type ViewKey = 'all' | 'torrents' | 'music';
  let viewMode = $state<ViewKey>('all');

  const VIEW_TABS: Array<{ key: ViewKey; label: string }> = [
    { key: 'all', label: 'All' },
    { key: 'torrents', label: 'Torrents' },
    { key: 'music', label: 'Music' },
  ];

  // The music group's own status pills: a track is never active, seeding
  // nor paused in the daemon's sense, so it gets its own vocabulary.
  type MusicFilterKey = 'all' | 'active' | 'acquired' | 'failed';
  let musicFilter = $state<MusicFilterKey>('all');

  const MUSIC_FILTERS: Array<{ key: MusicFilterKey; label: string }> = [
    { key: 'all', label: 'All' },
    { key: 'active', label: 'Active' },
    { key: 'acquired', label: 'Acquired' },
    { key: 'failed', label: 'Failed' },
  ];

  function musicStateGroup(state: string): 'active' | 'acquired' | 'failed' | 'skipped' {
    if (state === 'completed' || state === 'imported') return 'acquired';
    if (state === 'failed') return 'failed';
    if (state === 'skipped') return 'skipped';
    return 'active';
  }

  interface MusicGroup {
    key: string;
    watchId: number | null;
    name: string;
    cover: string;
    folder: string;
    manualOnly: boolean;
    done: number;
    failed: number;
    inFlight: number;
    total: number;
    progress: number;
    settled: number;
    completed: boolean;
    rows: MusicQueueRow[];
  }

  // Rows group by the collection they came from; the group's counts come
  // from the server's exact per-collection summaries, so a capped row list
  // still shows true progress. Single-track jobs (no watch id) group under
  // "Single tracks", last.
  const musicGroups = $derived.by((): MusicGroup[] => {
    const byId = new Map<number, MusicQueueCollection>();
    for (const entry of musicCollections()) byId.set(entry.watch_id, entry);
    const groups: MusicGroup[] = [];
    const index = new Map<string, MusicGroup>();
    const ensure = (key: string, watchId: number | null, fallbackName: string): MusicGroup => {
      const existing = index.get(key);
      if (existing) return existing;
      const created: MusicGroup = {
        key,
        watchId,
        name: fallbackName,
        cover: '',
        folder: '',
        manualOnly: false,
        done: 0,
        failed: 0,
        inFlight: 0,
        total: 0,
        progress: 0,
        settled: 0,
        completed: false,
        rows: [],
      };
      index.set(key, created);
      groups.push(created);
      return created;
    };
    for (const row of musicRows) {
      const watchId = row.watch_id;
      if (row.single === true || watchId === null) {
        const group = ensure('singles', null, 'Single tracks');
        group.rows.push(row);
        if (!group.cover && row.cover) group.cover = row.cover;
      } else {
        const group = ensure(`watch:${watchId}`, watchId, row.watch_name || `Watch ${watchId}`);
        group.rows.push(row);
        const entry = byId.get(watchId);
        if (entry) {
          if (entry.name) group.name = entry.name;
          group.cover = entry.cover ?? '';
          group.folder = entry.folder ?? '';
          group.manualOnly = entry.manual_only === true;
        }
      }
    }
    for (const group of groups) {
      const entry = group.watchId === null ? undefined : byId.get(group.watchId);
      if (entry) {
        group.done = entry.done;
        group.failed = entry.failed;
        group.inFlight = entry.in_flight;
        group.total = entry.total;
      } else {
        group.done = group.rows.filter((row) => musicStateGroup(row.state) === 'acquired').length;
        group.failed = group.rows.filter((row) => musicStateGroup(row.state) === 'failed').length;
        group.inFlight = group.rows.filter((row) => musicStateGroup(row.state) === 'active').length;
        group.total = group.rows.length;
      }
      const skipped = group.rows.filter((row) => musicStateGroup(row.state) === 'skipped').length;
      group.settled = group.done + group.failed + skipped;
      group.progress = group.total > 0 ? Math.round((group.done / group.total) * 100) : 0;
      group.completed = group.folder !== '' && group.done > 0 && group.inFlight === 0;
    }
    // Stable sort: single-track jobs always sit after the collections.
    groups.sort((a, b) => Number(a.key === 'singles') - Number(b.key === 'singles'));
    return groups;
  });

  const musicFilterEmpty = $derived(
    musicFilter !== 'all' &&
      musicGroups.every((group) => !group.rows.some((row) => musicStateGroup(row.state) === musicFilter)),
  );

  const musicHasSettled = $derived(musicGroups.some((group) => group.settled > 0 || group.failed > 0));

  function initialsOf(name: string): string {
    return name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word.charAt(0).toUpperCase())
      .join('');
  }

  function musicLibraryHref(folder: string): string {
    return pathFor('library', { kind: 'music', folder });
  }

  function openLibraryFolder(folder: string, event: MouseEvent): void {
    event.preventDefault();
    navigate(musicLibraryHref(folder));
  }

  const musicBusy = $state({ retry: false, clear: false });

  // A failed row retries by its own identity: an in-memory single-track job by
  // `key`, a watch row by `watch_id` + bare `match_key`.
  async function retryMusicRow(row: MusicQueueRow): Promise<void> {
    if (musicBusy.retry) return;
    const single = row.single === true || row.watch_id === null;
    musicBusy.retry = true;
    try {
      const payload = single
        ? { key: row.key }
        : {
            watch_id: row.watch_id,
            match_key:
              row.match_key ||
              (row.key.startsWith(`${row.watch_id}:`)
                ? row.key.slice(String(row.watch_id).length + 1)
                : row.key),
          };
      await api.retryMusicQueue(payload);
      pushToast({ message: `Retrying "${row.title}"`, kind: 'success' });
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Retry failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      musicBusy.retry = false;
    }
  }

  async function retryCollection(group: MusicGroup): Promise<void> {
    if (musicBusy.retry || group.watchId === null) return;
    musicBusy.retry = true;
    try {
      await api.retryMusicQueue({ watch_id: group.watchId });
      pushToast({ message: `Requeuing failed tracks for "${group.name}"`, kind: 'success' });
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Retry failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      musicBusy.retry = false;
    }
  }

  // "Clear done" is a view operation: it hides settled rows from the Queue
  // view only. Library files, .m3u exports and watch memberships are never
  // touched, and the copy on the buttons says so.
  async function clearMusicSettled(watchId?: number): Promise<void> {
    if (musicBusy.clear) return;
    musicBusy.clear = true;
    try {
      const res = await api.clearMusicQueue(watchId === undefined ? undefined : { watch_id: watchId });
      const totalCleared = (res.hidden ?? 0) + (res.singles_forgotten ?? 0);
      pushToast({
        message: `Cleared ${totalCleared} settled ${totalCleared === 1 ? 'row' : 'rows'} from the Queue view; no files were deleted`,
        kind: 'info',
      });
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Could not clear the music queue: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      musicBusy.clear = false;
    }
  }

  const addedLabel = (createdAt: number | null | undefined): string => {
    if (createdAt === null || createdAt === undefined) return '—';
    const stamp = new Date(Number(createdAt) * 1000);
    const pad = (value: number): string => String(value).padStart(2, '0');
    return `${stamp.getUTCFullYear()}-${pad(stamp.getUTCMonth() + 1)}-${pad(stamp.getUTCDate())} ${pad(stamp.getUTCHours())}:${pad(stamp.getUTCMinutes())}`;
  };

  // A track's own vocabulary. It is fetched rather than transferred, so the
  // labels say what the watch recorded instead of borrowing the daemon's
  // status names.
  function musicStateLabel(state: string): string {
    const labels: Record<string, string> = {
      queued: 'Queued',
      added: 'Queued',
      retry_pending: 'Retrying',
      downloading: 'Fetching',
      completed: 'Acquired',
      imported: 'Acquired',
      failed: 'Failed',
      skipped: 'Skipped',
    };
    return labels[state] ?? state;
  }

  function musicStateTone(state: string): string {
    if (state === 'completed' || state === 'imported') return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    if (state === 'failed') return 'bg-rose-500/15 text-rose-300 border-rose-500/40';
    if (state === 'skipped') return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    if (state === 'downloading') return 'bg-indigo-500/15 text-indigo-300 border-indigo-500/40';
    return 'bg-onyx-raised text-slate-300 border-onyx-border';
  }

  function rowLink(row: QueueRow): string | null {
    if (row.imdb_id) return pathFor('movie', { imdbId: row.imdb_id });
    if (row.tmdb_id) return pathFor('tvshow', { showId: String(row.tmdb_id) });
    return null;
  }

  function openMatch(row: QueueRow): void {
    const link = rowLink(row);
    navigate(link === null ? pathFor('library', { q: row.name }) : link);
  }

  function onNameClick(row: QueueRow): (event: MouseEvent) => void {
    return (event) => {
      event.preventDefault();
      event.stopPropagation();
      openMatch(row);
    };
  }

  function onRowKey(row: QueueRow): (event: KeyboardEvent) => void {
    return (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openMatch(row);
      }
    };
  }

  function stopThen(run: () => void): (event: MouseEvent) => void {
    return (event) => {
      event.stopPropagation();
      run();
    };
  }

  function barTone(row: QueueRow): string {
    const group = statusGroup(row);
    if (group === 'seeding') return 'bg-emerald-500';
    if (group === 'paused') return 'bg-amber-500';
    if (row.status_code < 0) return 'bg-rose-500';
    return 'bg-indigo-500';
  }

  function groupDotTone(row: QueueRow): string {
    const group = statusGroup(row);
    if (group === 'seeding') return 'bg-emerald-400';
    if (group === 'paused') return 'bg-amber-400';
    if (row.status_code < 0) return 'bg-rose-400';
    return 'bg-indigo-400';
  }

  async function actOn(row: QueueRow, action: string): Promise<void> {
    try {
      await api.queueAction(row.id, action);
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Queue action failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    }
  }

  async function submitMagnet(): Promise<void> {
    const value = magnet.trim();
    if (!value || addingMagnet) return;
    addingMagnet = true;
    try {
      await api.downloadMagnet(value);
      magnet = '';
      pushToast({ message: 'Magnet link queued for download', kind: 'success' });
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Could not add magnet: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      addingMagnet = false;
    }
  }

  function onMagnetSubmit(event: SubmitEvent): void {
    event.preventDefault();
    void submitMagnet();
  }

  async function runImport(): Promise<void> {
    if (importing) return;
    importing = true;
    try {
      const res = await api.importNow();
      const count = res?.imported_count ?? '0';
      pushToast({ message: `Library import scan finished (${count} imported)`, kind: 'success' });
      await refreshFromRest();
    } catch (failure) {
      pushToast({
        message: `Import failed: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    } finally {
      importing = false;
    }
  }

  async function deleteTorrent(row: QueueRow): Promise<void> {
    const approved = await askConfirmation({
      id: 'cancelDownload',
      title: 'Cancel download',
      message: `Remove "${row.name}" from the queue?`,
      kind: 'danger',
      confirmLabel: 'Remove',
    });
    if (!approved) return;
    try {
      await api.removeTorrent(row.id, true);
      pushToast({ message: `Removed "${row.name}" from queue`, kind: 'info' });
    } catch (failure) {
      pushToast({
        message: `Could not remove torrent: ${failure instanceof ApiError ? failure.detail : String(failure)}`,
        kind: 'error',
      });
    }
    await refreshFromRest();
  }

  const socketState = $state({ opened: false });
  $effect(() => {
    if (!socketState.opened) {
      socketState.opened = true;
      openSocket();
    }
  });
</script>

<div class="flex flex-col gap-6" data-testid="queue-page">
  <!-- Summary Header Card -->
  <header
    class="rounded-2xl p-5 bg-onyx-surface border border-onyx-border/80 shadow-lg shadow-black/30 space-y-4"
    data-testid="queue-header"
  >
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-2xl font-black text-white tracking-tight">Download Queue</h1>
        <div class="mt-1.5 flex flex-wrap items-center gap-3 text-xs">
          <span
            class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-medium {wsLive
              ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
              : 'bg-amber-500/10 border-amber-500/30 text-amber-300'}"
            data-testid="queue-connection"
            data-connected={wsLive}
          >
            <span class="w-1.5 h-1.5 rounded-full {wsLive ? 'bg-emerald-400' : 'bg-amber-400'}" aria-hidden="true"></span>
            <span data-testid="queue-connection-label">{wsLive ? 'Live over /ws/queue' : 'REST refresh fallback'}</span>
          </span>
          <span class="text-slate-300 font-semibold font-mono" data-testid="queue-count">{rows.length} torrents</span>
          {#if hasMusicActivity}
            <span class="text-slate-300 font-semibold font-mono" data-testid="queue-header-music-count">
              · {musicTotal() || musicRows.length} music tracks
            </span>
          {/if}
        </div>
      </div>

      <div class="flex items-center gap-4 text-xs font-mono">
        <div class="rounded-xl bg-onyx-obsidian/80 border border-onyx-border/80 px-3.5 py-2 flex items-center gap-2">
          <span class="text-indigo-400 font-bold">↓</span>
          <span class="text-white font-semibold" data-testid="queue-total-rate">{formatSpeed(totalDownloadRate())}</span>
        </div>
        <div class="rounded-xl bg-onyx-obsidian/80 border border-onyx-border/80 px-3.5 py-2 flex items-center gap-2">
          <span class="text-emerald-400 font-bold">↑</span>
          <span class="text-slate-200 font-semibold">{formatSpeed(totalUploadRate())}</span>
        </div>
      </div>
    </div>

    <!-- Overall progress bar -->
    <div class="space-y-1.5">
      <div class="flex items-center justify-between text-[11px] text-slate-400 font-mono">
        <span>Overall queue progress</span>
        <span>{overallProgress}%</span>
      </div>
      <div class="w-full h-2 rounded-full bg-onyx-obsidian overflow-hidden border border-onyx-border/60" data-testid="queue-overall-progress">
        <div
          class="block h-full rounded-full bg-gradient-to-r from-indigo-500 to-emerald-400 transition-[width] duration-300"
          style={`width: ${overallProgress}%`}
          data-testid="queue-overall-progress-fill"
          data-progress={overallProgress}
        ></div>
      </div>
    </div>

    {#if backendDown()}
      <div
        class="flex flex-wrap items-center justify-between gap-3 rounded-xl px-4 py-2.5 bg-amber-950/50 border border-amber-700/50 text-amber-200 text-xs"
        role="status"
        aria-live="polite"
        data-testid="queue-outage"
      >
        <span data-testid="retry-countdown" data-retry-ms={retryDelayMs()}>
          {formatEta(retryDelayMs() / 1000)} until the next queue retry — data may be stale
        </span>
        <button
          class="rounded-lg px-3 py-1 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-amber-100 font-semibold cursor-pointer"
          type="button"
          data-testid="queue-retry-now"
          onclick={async () => {
            await retryNow();
          }}
        >
          Retry now
        </button>
      </div>
    {/if}
  </header>

  <!-- Top-level view switcher: All keeps both sources on one page, Torrents
       and Music focus a single source each. -->
  <div
    class="flex flex-wrap items-center gap-2"
    role="tablist"
    aria-label="Queue sources"
    data-testid="queue-view-tabs"
  >
    {#each VIEW_TABS as tab (tab.key)}
      {@const active = viewMode === tab.key}
      {@const tabCount =
        tab.key === 'torrents'
          ? rows.length
          : tab.key === 'music'
            ? musicTotal() || musicRows.length
            : rows.length + (musicTotal() || musicRows.length)}
      <button
        class="rounded-full px-4 py-1.5 text-xs sm:text-sm font-semibold border transition-colors cursor-pointer {active
          ? 'bg-indigo-600 text-white border-indigo-500 shadow-sm shadow-indigo-950/50'
          : 'bg-onyx-surface text-slate-300 border-onyx-border hover:border-slate-500 hover:text-white'}"
        type="button"
        role="tab"
        aria-selected={active}
        data-testid="queue-view-tab"
        data-view={tab.key}
        data-active={active}
        onclick={() => (viewMode = tab.key)}
      >
        {tab.label} <span class="font-mono text-[11px] opacity-75" data-testid="queue-view-tab-count">{tabCount}</span>
      </button>
    {/each}
  </div>

  {#if viewMode !== 'music'}
  <!-- Magnet Bar + Run Import -->
  <div
    class="rounded-2xl p-4 bg-onyx-surface border border-onyx-border/80 flex flex-col md:flex-row items-stretch md:items-center gap-3"
    data-testid="queue-controls"
  >
    <form class="flex-1 flex items-center gap-2" data-testid="magnet-bar" onsubmit={onMagnetSubmit}>
      <input
        class="flex-1 rounded-xl px-3.5 py-2.5 bg-onyx-obsidian border border-onyx-border text-xs sm:text-sm text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
        type="text"
        placeholder="Paste a magnet link or torrent URI…"
        aria-label="Magnet link"
        data-testid="magnet-input"
        bind:value={magnet}
      />
      <button
        class="rounded-xl px-4 py-2.5 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs sm:text-sm font-semibold transition-colors whitespace-nowrap cursor-pointer"
        type="submit"
        data-testid="magnet-submit"
        disabled={magnet.trim() === '' || addingMagnet}
      >
        {addingMagnet ? 'Adding…' : 'Add magnet'}
      </button>
    </form>

    <button
      class="inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 bg-onyx-raised hover:bg-slate-700 disabled:opacity-60 border border-onyx-border text-slate-100 text-xs sm:text-sm font-semibold transition-colors whitespace-nowrap cursor-pointer"
      type="button"
      disabled={importing}
      data-testid="import-now"
      onclick={() => void runImport()}
    >
      {#if importing}
        <span class="w-3.5 h-3.5 rounded-full border-2 border-slate-200 border-t-transparent animate-spin" aria-hidden="true"></span>
      {/if}
      <span>Run Import Now</span>
    </button>
  </div>

  <!-- Status Filter Pills + Queue Search + Expand/Collapse -->
  <div class="flex flex-wrap items-center gap-2" role="group" aria-label="Filter torrents by status" data-testid="queue-filter-pills">
    {#each FILTERS as filter}
      {@const active = activeFilter === filter.key}
      <button
        class="rounded-full px-3.5 py-1.5 text-xs font-semibold border transition-colors cursor-pointer {active
          ? 'bg-indigo-600 text-white border-indigo-500 shadow-sm shadow-indigo-950/50'
          : 'bg-onyx-surface text-slate-300 border-onyx-border hover:border-slate-500 hover:text-white'}"
        type="button"
        data-testid="queue-filter-pill"
        data-filter={filter.key}
        data-active={active}
        aria-pressed={active}
        onclick={() => (activeFilter = filter.key)}
      >{filter.label}</button>
    {/each}
    <div class="relative w-full sm:w-52 sm:ml-2">
      <input
        class="w-full rounded-full px-3.5 py-1.5 bg-onyx-surface border border-onyx-border text-xs text-white placeholder-slate-500 focus:outline-none focus:border-indigo-500"
        type="search"
        placeholder="Filter by show or movie…"
        aria-label="Filter queue by title"
        data-testid="queue-search-input"
        bind:value={queueSearch}
      />
    </div>
    {#if torrentGroups.length > 1}
      <button
        class="rounded-full px-3 py-1.5 text-xs font-semibold border border-onyx-border bg-onyx-surface hover:border-slate-500 text-slate-300 hover:text-white transition-colors cursor-pointer"
        type="button"
        data-testid="queue-toggle-all"
        aria-expanded={allGroupsExpanded}
        onclick={toggleAllGroups}
      >{allGroupsExpanded ? 'Collapse all' : 'Expand all'}</button>
    {/if}
    <span class="ml-auto text-xs text-slate-500 font-mono">
      {counts.active} active · {counts.seeding} seeding · {counts.paused} paused
    </span>
  </div>

  <!-- Torrent Groups (organized per show / movie) -->
  <div class="flex flex-col gap-3" data-testid="queue-list" aria-live="polite">
    {#each torrentGroups as group (group.key)}
      {@const isOpen = !collapsedGroups[group.key]}
      {@const href = groupLink(group)}
      {@const typeLabel = group.mediaType === 'tv' ? 'TV' : group.mediaType === 'movie' ? 'Movie' : 'Torrent'}
      {@const typeTone =
        group.mediaType === 'tv'
          ? 'bg-indigo-500/15 border-indigo-400/35 text-indigo-300'
          : group.mediaType === 'movie'
            ? 'bg-sky-500/15 border-sky-400/35 text-sky-300'
            : 'bg-onyx-raised border-onyx-border text-slate-300'}
      {@const barFill =
        group.activeCount > 0
          ? 'bg-indigo-500'
          : group.pausedCount > 0 && group.seedingCount === 0
            ? 'bg-amber-500'
            : 'bg-emerald-500'}
      <details
        class="rounded-2xl bg-onyx-surface border border-onyx-border/80 shadow-md shadow-black/30 overflow-hidden"
        data-testid="queue-group"
        data-group-key={group.key}
        data-media-type={group.mediaType}
        data-count={group.rows.length}
        open={isOpen}
        ontoggle={(event) => onGroupToggle(group.key, event)}
      >
        <summary
          class="list-none px-4 sm:px-5 py-3.5 bg-onyx-obsidian/55 hover:bg-onyx-raised/50 transition-colors cursor-pointer select-none flex flex-wrap items-center gap-3 [&::-webkit-details-marker]:hidden"
          data-testid="queue-group-summary"
        >
          <svg
            aria-hidden="true"
            class="w-4 h-4 text-slate-400 shrink-0 transition-transform duration-150 {isOpen ? 'rotate-90' : ''}"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7" />
          </svg>

          <span class="rounded-md border px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider shrink-0 {typeTone}">
            {typeLabel}
          </span>

          <div class="min-w-0 flex-1 flex flex-wrap items-center gap-2">
            {#if href}
              <a
                class="text-sm sm:text-base font-bold text-white hover:text-indigo-300 truncate transition-colors"
                href={href}
                data-testid="queue-group-title"
                onclick={(event) => openGroupTarget(group, event)}
              >{group.title}</a>
            {:else}
              <span class="text-sm sm:text-base font-bold text-white truncate" data-testid="queue-group-title">
                {group.title}
              </span>
            {/if}
            {#if group.year}
              <span class="text-xs font-mono text-slate-400">({group.year})</span>
            {/if}
            <span
              class="rounded-full bg-onyx-raised border border-onyx-border px-2 py-0.5 text-[11px] font-mono text-slate-300"
              data-testid="queue-group-count"
            >
              {group.rows.length} {group.rows.length === 1 ? 'item' : 'items'}
            </span>
            <span class="text-[11px] font-mono text-slate-400 hidden sm:inline">
              {[
                group.activeCount > 0 ? `${group.activeCount} active` : '',
                group.seedingCount > 0 ? `${group.seedingCount} seeding` : '',
                group.pausedCount > 0 ? `${group.pausedCount} paused` : '',
              ]
                .filter(Boolean)
                .join(' · ')}
            </span>
          </div>

          <div class="flex items-center gap-3 shrink-0 ml-auto">
            {#if group.downloadRate > 0}
              <span class="text-xs font-mono text-indigo-300 font-semibold">
                ↓ {formatSpeed(group.downloadRate)}
              </span>
            {/if}
            <div class="hidden sm:flex items-center gap-2 w-28">
              <div class="flex-1 h-1.5 rounded-full bg-onyx-obsidian overflow-hidden border border-onyx-border/60">
                <div class="block h-full rounded-full {barFill}" style={`width: ${group.progress}%`}></div>
              </div>
              <span class="w-9 text-right text-[11px] font-mono font-semibold text-slate-300 tabular-nums">
                {group.progress}%
              </span>
            </div>
            {#if group.rows.length > 1}
              {#if group.pausedCount > 0}
                <button
                  class="rounded-lg px-2.5 py-1 bg-emerald-500/15 hover:bg-emerald-600 border border-emerald-500/35 text-emerald-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                  type="button"
                  data-testid="queue-group-resume-all"
                  disabled={groupActionBusy !== null}
                  onclick={(event) => void actOnGroup(group, 'resume', event)}
                >Resume all</button>
              {/if}
              {#if group.activeCount + group.seedingCount > 0}
                <button
                  class="rounded-lg px-2.5 py-1 bg-amber-500/15 hover:bg-amber-600 border border-amber-500/35 text-amber-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                  type="button"
                  data-testid="queue-group-pause-all"
                  disabled={groupActionBusy !== null}
                  onclick={(event) => void actOnGroup(group, 'pause', event)}
                >Pause all</button>
              {/if}
            {/if}
          </div>
        </summary>

        <div class="divide-y divide-onyx-border/60 border-t border-onyx-border/70" data-testid="queue-group-rows">
          {#each group.rows as row (String(row.id))}
            {@const clamped = Math.min(100, Math.max(0, row.progress))}
            {@const epTag = group.mediaType === 'tv' ? episodeLabel(row) : null}
            <div
              class="px-4 sm:px-5 py-3.5 hover:bg-onyx-raised/45 transition-colors cursor-pointer space-y-2.5"
              data-testid="queue-row"
              data-id={String(row.id)}
              data-group={statusGroup(row)}
              role="button"
              tabindex="0"
              onclick={() => openMatch(row)}
              onkeydown={onRowKey(row)}
            >
              <div class="flex flex-col md:flex-row md:items-center justify-between gap-2.5">
                <div class="flex items-center gap-2.5 min-w-0 flex-1">
                  <span class="w-2.5 h-2.5 rounded-full shrink-0 {groupDotTone(row)}" aria-hidden="true"></span>
                  {#if epTag}
                    <span
                      class="rounded-md bg-onyx-obsidian border border-onyx-border px-1.5 py-0.5 text-[11px] font-mono font-bold text-indigo-300 shrink-0"
                      data-testid="queue-episode-tag"
                    >{epTag}</span>
                  {/if}
                  <a
                    class="text-xs sm:text-sm font-semibold text-white hover:text-indigo-300 truncate transition-colors"
                    href={rowLink(row)}
                    data-testid="queue-name"
                    onclick={onNameClick(row)}
                  >{row.name}</a>
                </div>

                <div class="flex flex-wrap items-center gap-1.5 shrink-0">
                  <button
                    class="w-8 h-8 rounded-lg bg-onyx-obsidian hover:bg-slate-700 border border-onyx-border text-slate-300 hover:text-white text-xs font-bold flex items-center justify-center transition-colors cursor-pointer"
                    type="button"
                    title="Increase priority"
                    data-testid="priority-up"
                    onclick={stopThen(() => void actOn(row, 'priority/up'))}
                  >↑</button>
                  <button
                    class="w-8 h-8 rounded-lg bg-onyx-obsidian hover:bg-slate-700 border border-onyx-border text-slate-300 hover:text-white text-xs font-bold flex items-center justify-center transition-colors cursor-pointer"
                    type="button"
                    title="Decrease priority"
                    data-testid="priority-down"
                    onclick={stopThen(() => void actOn(row, 'priority/down'))}
                  >↓</button>
                  {#if statusGroup(row) === 'paused'}
                    <button
                      class="rounded-lg px-3 py-1.5 bg-emerald-500/15 hover:bg-emerald-600 border border-emerald-500/35 text-emerald-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                      type="button"
                      data-testid="queue-resume"
                      onclick={stopThen(() => void actOn(row, 'resume'))}
                    >Resume</button>
                  {:else}
                    <button
                      class="rounded-lg px-3 py-1.5 bg-amber-500/15 hover:bg-amber-600 border border-amber-500/35 text-amber-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                      type="button"
                      data-testid="queue-pause"
                      onclick={stopThen(() => void actOn(row, 'pause'))}
                    >Pause</button>
                  {/if}
                  <button
                    class="rounded-lg px-3 py-1.5 bg-rose-500/10 hover:bg-rose-600 border border-rose-500/35 text-rose-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                    type="button"
                    data-testid="delete-torrent"
                    onclick={stopThen(() => void deleteTorrent(row))}
                  >Cancel + delete</button>
                </div>
              </div>

              <!-- Visible Progress Bar -->
              <div class="flex items-center gap-3">
                <div class="flex-1 h-2 rounded-full bg-onyx-obsidian overflow-hidden border border-onyx-border/60" data-testid="queue-progress-track">
                  <div
                    class="block h-full rounded-full transition-[width] duration-300 {barTone(row)}"
                    style={`width: ${clamped}%`}
                    data-testid="progress_percent"
                    data-progress={row.progress}
                  ></div>
                </div>
                <span class="w-12 text-right text-xs font-mono font-semibold text-slate-300 tabular-nums">
                  {clamped}%
                </span>
              </div>

              <!-- Transfer Stats Strip -->
              <div class="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs font-mono text-slate-400">
                <span>Size <strong class="text-slate-200 font-medium" data-testid="queue-size">{formatBytes(row.total_size)}</strong></span>
                <span>Speed <strong class="text-indigo-300 font-medium" data-testid="queue-download-rate">{formatSpeed(row.rate_download)}</strong></span>
                <span>Transferred <strong class="text-slate-200 font-medium" data-testid="queue-uploaded">{formatBytes(Number(row.uploaded ?? (row.progress / 100) * row.total_size))}</strong></span>
                <span>ETA <strong class="text-slate-200 font-medium" data-testid="queue-eta">{formatEta(row.eta)}</strong></span>
                <span>Seeds <strong class="text-emerald-400 font-medium" data-testid="queue-seeds">{row.seeds ?? 0}</strong></span>
                <span class="ml-auto text-slate-500" data-testid="queue-added">{addedLabel(row.created_at)}</span>
              </div>
            </div>
          {/each}
        </div>
      </details>
    {:else}
      <!-- In All, music activity leads the page: with zero torrents but a
           music queue alive, the empty-torrent placeholder would push the
           music group below an apology. Every other case still explains
           itself. -->
      {#if !(viewMode === 'all' && rows.length === 0 && hasMusicActivity)}
      <div class="rounded-2xl py-16 px-6 bg-onyx-surface/70 border border-onyx-border text-center text-sm text-slate-400" data-testid="queue-empty">
        No torrents match this filter.
      </div>
      {/if}
    {/each}
  </div>
  {/if}

  <!-- Music gets its own labelled group rather than extra rows in the list
       above: a track has no infohash, no transfer rate and no daemon id, so
       pause, priority and removal cannot be honored on it. It still lives
       on this page because this is where a download is started, and where a
       person expects to see it finish. -->
  {#if viewMode !== 'torrents' && (musicRows.length > 0 || musicTotal() > 0 || musicCollections().length > 0)}
    <section
      class="flex flex-col gap-3 rounded-2xl p-4 sm:p-5 bg-onyx-surface border border-onyx-border/80 shadow-lg shadow-black/30"
      data-testid="queue-music-group"
      aria-label="Music downloads"
    >
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="text-sm font-bold uppercase tracking-wide text-slate-300" data-testid="queue-music-title">
          Music
        </h2>
        <span class="text-[11px] font-mono text-slate-400" data-testid="queue-music-count">
          {musicRows.length === musicTotal()
            ? `${musicTotal()} tracks`
            : `${musicRows.length} of ${musicTotal()} tracks`}
        </span>
        {#if musicInFlight() > 0}
          <span class="text-[11px] font-mono text-indigo-300" data-testid="queue-music-in-flight">
            {musicInFlight()} being fetched
          </span>
        {/if}
        <div class="ml-auto flex items-center gap-1.5">
          {#if musicHasSettled}
            <button
              class="rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
              type="button"
              data-testid="queue-music-clear-all"
              title="Hides settled rows from the Queue view only. Library files and playlist memberships are untouched."
              disabled={musicBusy.clear}
              onclick={() => void clearMusicSettled()}
            >
              Clear done
            </button>
          {/if}
          <button
            class="rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
            type="button"
            data-testid="queue-music-watches"
            aria-label="Open the watched playlists these tracks came from"
            title="The watches that fetched these tracks"
            onclick={() => navigate(pathFor('playlists'))}
          >
            Watches
          </button>
        </div>
      </div>

      <!-- Music status filter pills: the track's own state vocabulary,
           never the daemon's active/seeding/paused buckets. -->
      <div
        class="flex flex-wrap items-center gap-2"
        role="group"
        aria-label="Filter music rows by status"
        data-testid="queue-music-filters"
      >
        {#each MUSIC_FILTERS as filter (filter.key)}
          {@const active = musicFilter === filter.key}
          <button
            class="rounded-full px-3.5 py-1.5 text-xs font-semibold border transition-colors cursor-pointer {active
              ? 'bg-indigo-600 text-white border-indigo-500 shadow-sm shadow-indigo-950/50'
              : 'bg-onyx-surface text-slate-300 border-onyx-border hover:border-slate-500 hover:text-white'}"
            type="button"
            data-testid="queue-music-filter-pill"
            data-filter={filter.key}
            data-active={active}
            aria-pressed={active}
            onclick={() => (musicFilter = filter.key)}
          >{filter.label}</button>
        {/each}
      </div>
      <div class="flex flex-col gap-3" data-testid="queue-music-collections">
        {#each musicGroups as group (group.key)}
          {@const shownRows =
            musicFilter === 'all'
              ? group.rows
              : group.rows.filter((row) => musicStateGroup(row.state) === musicFilter)}
          {#if shownRows.length > 0}
            <div
              class="rounded-2xl border border-onyx-border/70 bg-onyx-surface/70 p-3.5 space-y-3"
              data-testid="queue-music-collection"
              data-watch-id={group.watchId === null ? '' : String(group.watchId)}
              data-singles={group.watchId === null}
            >
              <!-- Group header: cover art, name, the collection's exact
                   completion progress, and the group's own actions. -->
              <div class="flex flex-wrap items-center gap-3">
                {#if group.cover}
                  <img
                    class="w-10 h-10 rounded-lg object-cover border border-onyx-border/60 shrink-0"
                    src={group.cover}
                    alt={`Cover for ${group.name}`}
                    loading="lazy"
                    data-testid="queue-music-collection-cover"
                  />
                {:else}
                  <span
                    class="w-10 h-10 rounded-lg shrink-0 flex items-center justify-center bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 border border-onyx-border/60 text-[11px] font-black tracking-wider text-slate-400"
                    role="img"
                    aria-label={`No artwork for ${group.name}`}
                    data-testid="queue-music-collection-cover-fallback"
                  >
                    {initialsOf(group.name) || '?'}
                  </span>
                {/if}
                <div class="min-w-0 flex-1 space-y-1.5">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="truncate text-sm font-bold text-white" data-testid="queue-music-collection-name">
                      {group.name}
                    </span>
                    {#if group.manualOnly}
                      <span
                        class="rounded-full border border-onyx-border px-1.5 py-px text-[9px] font-semibold uppercase tracking-wide text-slate-400"
                        data-testid="queue-music-manual"
                        title="A manual one-shot download, grouped like any watch"
                      >
                        Manual
                      </span>
                    {/if}
                    <span class="text-[11px] font-mono text-slate-400" data-testid="queue-music-collection-progress-label">
                      {group.done}/{group.total} acquired{group.failed > 0 ? ` · ${group.failed} failed` : ''}{group.inFlight > 0
                        ? ` · ${group.inFlight} fetching`
                        : ''}
                    </span>
                  </div>
                  <div
                    class="h-1.5 rounded-full bg-onyx-obsidian overflow-hidden border border-onyx-border/60"
                    data-testid="queue-music-progress"
                  >
                    <div
                      class="block h-full rounded-full bg-gradient-to-r from-indigo-500 to-emerald-400 transition-[width] duration-300"
                      style={`width: ${group.progress}%`}
                      data-testid="queue-music-progress-fill"
                      data-progress={group.progress}
                      data-done={group.done}
                      data-total={group.total}
                    ></div>
                  </div>
                </div>
                <div class="flex flex-wrap items-center gap-1.5 shrink-0">
                  {#if group.failed > 0 && group.watchId !== null}
                    <button
                      class="rounded-lg px-2.5 py-1 bg-amber-500/15 hover:bg-amber-600 border border-amber-500/35 text-amber-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                      type="button"
                      data-testid="queue-music-retry-failed"
                      disabled={musicBusy.retry}
                      onclick={() => void retryCollection(group)}
                    >
                      Retry failed
                    </button>
                  {/if}
                  {#if group.settled > 0 && group.watchId !== null}
                    <button
                      class="rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                      type="button"
                      data-testid="queue-music-clear-done"
                      title="Hides settled rows from the Queue view only. Library files and playlist memberships are untouched."
                      disabled={musicBusy.clear}
                      onclick={() => void clearMusicSettled(group.watchId ?? undefined)}
                    >
                      Clear done
                    </button>
                  {/if}
                  {#if group.completed}
                    <a
                      class="rounded-lg px-2.5 py-1 bg-indigo-500/15 hover:bg-indigo-600 border border-indigo-500/35 text-indigo-300 hover:text-white text-[11px] font-semibold transition-colors"
                      href={musicLibraryHref(group.folder)}
                      data-testid="queue-music-open-library"
                      onclick={(event: MouseEvent) => openLibraryFolder(group.folder, event)}
                    >
                      Open in Library
                    </a>
                  {/if}
                </div>
              </div>
              <div class="flex flex-col gap-2" data-testid="queue-music-rows">
                {#each shownRows as row (row.key)}
                  <div
                    class="flex items-center gap-3 rounded-xl border border-onyx-border/70 bg-onyx-surface/70 px-3 py-2"
                    data-testid="queue-music-row"
                    data-state={row.state}
                  >
                    <div class="min-w-0 flex-1 space-y-0.5">
                      <div class="flex items-baseline gap-2">
                        <span class="truncate text-sm font-semibold text-white" data-testid="queue-music-name">
                          {row.title}
                        </span>
                        <span class="truncate text-[11px] text-slate-400">
                          {row.artist}{row.album ? ` · ${row.album}` : ''}{row.position > 0 ? ` · #${row.position}` : ''}
                        </span>
                      </div>
                      {#if row.destination}
                        <!-- The destination is the proof a finished track is really
                             here, and the address a person would go look for it. -->
                        <span class="block truncate font-mono text-[10px] text-slate-500" data-testid="queue-music-destination">
                          music/{row.destination}
                        </span>
                      {/if}
                      {#if row.reason}
                        <span class="block truncate text-[10px] text-rose-300" data-testid="queue-music-reason">{row.reason}</span>
                      {/if}
                    </div>
                    <div class="flex items-center gap-1.5 shrink-0">
                      {#if musicStateGroup(row.state) === 'failed'}
                        <button
                          class="rounded-lg px-2.5 py-1 bg-amber-500/15 hover:bg-amber-600 border border-amber-500/35 text-amber-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
                          type="button"
                          data-testid="queue-music-retry"
                          disabled={musicBusy.retry}
                          onclick={() => void retryMusicRow(row)}
                        >
                          Retry
                        </button>
                      {/if}
                      {#if musicStateGroup(row.state) === 'acquired' && row.folder}
                        <a
                          class="rounded-lg px-2.5 py-1 bg-indigo-500/15 hover:bg-indigo-600 border border-indigo-500/35 text-indigo-300 hover:text-white text-[11px] font-semibold transition-colors"
                          href={musicLibraryHref(row.folder)}
                          data-testid="queue-music-open-library"
                          onclick={(event: MouseEvent) => openLibraryFolder(row.folder ?? '', event)}
                        >
                          Open in Library
                        </a>
                      {/if}
                      <span
                        class="shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide {musicStateTone(
                          row.state,
                        )}"
                        data-testid="queue-music-state"
                      >
                        {musicStateLabel(row.state)}
                      </span>
                    </div>
                  </div>
                {/each}
              </div>
            </div>
          {/if}
        {/each}
        {#if musicFilterEmpty}
          <div
            class="rounded-2xl py-10 px-6 bg-onyx-surface/70 border border-onyx-border text-center text-sm text-slate-400"
            data-testid="queue-music-empty"
          >
            No music rows match this filter.
          </div>
        {/if}
      </div>
      <p class="text-[11px] text-slate-500" data-testid="queue-music-note">
        Fetched without Transmission: pause, priority and removal belong to the torrents above. Clear done
        only hides settled rows from this view; it never deletes library files or playlist memberships.
      </p>
    </section>
  {/if}
</div>
