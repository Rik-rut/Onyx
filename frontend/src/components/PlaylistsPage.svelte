<!-- /playlists: watched playlists as cards — cover, source badge, check interval,
     enable switch, completion progress, and the three actions a watch has:
     check now, switch, forget. A disabled watch shows as frozen, because that
     is what it means: no checks, no downloads, no pruning. -->
<script lang="ts">
  import { navigate } from '../lib/router.svelte';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';
  import type { PlaylistWatchRow } from '../lib/api';
  import {
    actionError,
    add as addLink,
    checkNow,
    errorText,
    invalidate,
    isLoaded,
    isLoading,
    lastSweep,
    refreshIfStale,
    remove,
    toggle,
    watches,
  } from '../lib/stores/playlists.svelte';

  interface CardRow {
    id: number;
    name: string;
    source: string;
    kind: string;
    url: string;
    cover: string;
    initials: string;
    interval: string;
    enabled: boolean;
    done: number;
    total: number;
    failed: number;
    percent: number;
    checked: string;
    file: string;
    /** The library folder this collection files into; empty hides the link. */
    folder: string;
    toggleClick: (event: MouseEvent) => void;
    checkClick: (event: MouseEvent) => void;
    forgetClick: (event: MouseEvent) => void;
  }

  const box = $state({
    link: '',
    interval: 60,
    brokenCovers: {} as Record<number, boolean>,
  });
  // One busy flag per watch: check, toggle and forget each disable the card's
  // actions and spin an indicator while their request is in flight.
  const busy = $state<Record<number, boolean>>({});

  $effect(() => {
    void refreshIfStale(15_000);
  });

  const intervals = [
    { minutes: 15, label: '15 min' },
    { minutes: 60, label: '1 hour' },
    { minutes: 360, label: '6 hours' },
    { minutes: 1440, label: '1 day' },
  ];

  function initialsOf(name: string): string {
    return name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? '')
      .join('');
  }

  function intervalLabel(minutes: number): string {
    if (minutes < 60) return `${minutes} min`;
    if (minutes < 1440) return `${Math.round(minutes / 60)} hour${minutes === 60 ? '' : 's'}`;
    const days = Math.round(minutes / 1440);
    return `${days} day${days === 1 ? '' : 's'}`;
  }

  function checkedLabel(stamp: number | null | undefined): string {
    if (!stamp) return 'never';
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - Number(stamp)));
    if (seconds < 90) return 'just now';
    if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
    if (seconds < 172800) return `${Math.round(seconds / 3600)} h ago`;
    return `${Math.round(seconds / 86400)} d ago`;
  }

  function percentOf(done: number, total: number): number {
    if (total <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
  }

  // The library link for a collection's folder. `folder` rides on the watch
  // row when the backend reports it; an absent or empty folder hides the link.
  function libraryPathOf(source: PlaylistWatchRow): string {
    const folder = source.folder ?? '';
    return folder === '' ? '' : `/library?kind=music&folder=${encodeURIComponent(folder)}`;
  }

  function openInLibrary(path: string, event: MouseEvent): void {
    event.preventDefault();
    navigate(path);
  }

  async function addWatch(): Promise<void> {
    const link = box.link.trim();
    if (link === '') return;
    const outcome = await addLink(link, box.interval);
    if (outcome.ok) {
      pushToast({ message: outcome.message, kind: 'info' });
    } else {
      pushToast({ message: outcome.message, kind: 'error' });
    }
    box.link = '';
  }

  async function switchWatch(row: CardRow): Promise<void> {
    if (busy[row.id]) return;
    busy[row.id] = true;
    const updated = await toggle(row.id);
    busy[row.id] = false;
    if (updated !== null) {
      pushToast({
        message: `${row.name} ${updated.enabled ? 'is checking again' : 'is frozen: no checks, no pruning'}`,
        kind: 'info',
      });
    }
  }

  async function check(row: CardRow): Promise<void> {
    if (busy[row.id] || !row.enabled) return;
    busy[row.id] = true;
    const outcome = await checkNow(row.id);
    busy[row.id] = false;
    if (outcome === null) return;
    if (outcome.sweep) {
      const sweep = outcome.sweep;
      const parts = [
        sweep.downloaded.length > 0 ? `${sweep.downloaded.length} new` : null,
        sweep.pruned.length > 0 ? `${sweep.pruned.length} retired` : null,
        sweep.failed.length > 0 ? `${sweep.failed.length} failed` : null,
      ].filter(Boolean);
      pushToast({
        message: `${row.name}: ${parts.length > 0 ? parts.join(', ') : 'nothing new'}`,
        kind: sweep.error ? 'error' : 'info',
      });
    } else {
      pushToast({
        message: `Checking ${row.name} — live progress in Queue`,
        kind: 'info',
      });
    }
  }

  async function forget(row: CardRow): Promise<void> {
    if (busy[row.id]) return;
    busy[row.id] = true;
    const approved = await askConfirmation({
      id: `forget-${row.id}`,
      title: 'Forget this playlist',
      message: `Stop watching ${row.name}? The files you already downloaded stay where they are.`,
      kind: 'danger',
      confirmLabel: 'Forget it',
    });
    if (!approved) {
      busy[row.id] = false;
      return;
    }
    const name = await remove(row.id);
    busy[row.id] = false;
    if (name !== null) pushToast({ message: `Stopped watching ${name}`, kind: 'info' });
  }

  function cardRows(): CardRow[] {
    return watches().map((source) => {
      const row: CardRow = {
        id: source.id,
        name: source.name,
        source: source.source,
        kind: source.kind,
        url: source.url,
        cover: source.cover ?? '',
        initials: initialsOf(source.name),
        interval: intervalLabel(Number(source.interval_minutes) || 60),
        enabled: Number(source.enabled) === 1,
        done: Number(source.done) || 0,
        total: Number(source.track_count) || 0,
        failed: Number(source.failed) || 0,
        percent: percentOf(Number(source.done) || 0, Number(source.track_count) || 0),
        checked: checkedLabel(source.last_checked_at),
        file: source.playlist_file,
        folder: libraryPathOf(source),
        toggleClick: () => undefined,
        checkClick: () => undefined,
        forgetClick: () => undefined,
      };
      row.toggleClick = (event: MouseEvent) => {
        event.stopPropagation();
        void switchWatch(row);
      };
      row.checkClick = (event: MouseEvent) => {
        event.stopPropagation();
        void check(row);
      };
      row.forgetClick = (event: MouseEvent) => {
        event.stopPropagation();
        void forget(row);
      };
      return row;
    });
  }

  const rows = $derived(cardRows());
  const sweep = $derived(lastSweep());
</script>

<div class="flex flex-col gap-6" data-testid="playlists-page">
  <header class="flex flex-wrap items-center justify-between gap-4">
    <div>
      <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight">Playlist Watches</h1>
      <p class="mt-1 text-xs sm:text-sm text-slate-400">
        Paste a Spotify, Deezer or YouTube Music link to follow it: new tracks arrive on the interval,
        and tracks that leave go to the music trash
      </p>
    </div>
    <button
      type="button"
      class="rounded-xl px-4 py-2 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-xs font-semibold text-slate-200 hover:text-white transition-colors cursor-pointer"
      onclick={() => void refreshIfStale(0)}
    >
      Refresh
    </button>
  </header>

  <!-- Add-a-watch control -->
  <div class="flex flex-wrap items-center gap-3 rounded-2xl p-4 bg-onyx-surface/70 border border-onyx-border" data-testid="watch-add">
    <input
      class="min-w-0 flex-1 rounded-lg bg-onyx-obsidian border border-onyx-border px-3 py-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
      type="url"
      data-testid="watch-link-input"
      placeholder="https://open.spotify.com/playlist/…"
      aria-label="Playlist link to watch"
      bind:value={box.link}
      onkeydown={(event: KeyboardEvent) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          void addWatch();
        }
      }}
    />
    <div class="inline-flex items-center gap-1.5" role="group" aria-label="Check interval">
      {#each intervals as option (option.minutes)}
        <button
          type="button"
          class="rounded-lg px-2.5 py-1 text-[11px] font-semibold transition-colors cursor-pointer {box.interval === option.minutes
            ? 'bg-indigo-600 text-white'
            : 'bg-onyx-raised text-slate-400 hover:text-white'}"
          data-testid="interval-choice"
          data-minutes={option.minutes}
          aria-pressed={box.interval === option.minutes}
          onclick={() => (box.interval = option.minutes)}
        >
          {option.label}
        </button>
      {/each}
    </div>
    <button
      type="button"
      class="rounded-lg px-3 py-1.5 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold cursor-pointer"
      data-testid="watch-add-button"
      onclick={() => void addWatch()}
    >
      Watch it
    </button>
  </div>

  {#if actionError()}
    <div
      class="rounded-xl px-4 py-3 bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs sm:text-sm"
      data-testid="playlists-action-error"
      role="status"
    >
      {actionError()}
    </div>
  {/if}

  {#if sweep}
    <div class="text-xs text-slate-500" data-testid="last-sweep" role="status">
      Last check: {sweep.downloaded.length > 0 ? `${sweep.downloaded.length} downloaded` : 'nothing new'}
      {sweep.pruned.length > 0 ? ` · ${sweep.pruned.length} moved to the music trash` : ''}
      {sweep.error ? ` · ${sweep.error}` : ''}
    </div>
  {/if}

  {#if errorText() && !isLoaded()}
    <div
      class="rounded-2xl p-6 bg-onyx-surface border border-amber-700/40 flex flex-wrap items-center justify-between gap-4"
      data-testid="playlists-error"
      role="status"
      aria-live="polite"
    >
      <div class="space-y-1">
        <p class="text-sm font-semibold text-amber-300">Could not load playlist watches</p>
        <p class="text-xs text-slate-400" data-testid="playlists-error-message">{errorText()}</p>
      </div>
      <button
        class="rounded-xl px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold cursor-pointer"
        type="button"
        data-testid="playlists-retry"
        onclick={() => {
          invalidate();
          void refreshIfStale(0);
        }}
      >
        Retry now
      </button>
    </div>
  {:else if isLoading() && !isLoaded()}
    <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-5" data-testid="playlists-loading" aria-live="polite">
      <span class="sr-only">Loading playlist watches…</span>
      {#each [0, 1, 2] as _}
        <div class="rounded-2xl border border-onyx-border/60 bg-onyx-surface overflow-hidden">
          <div class="h-32 w-full skeleton-pulse"></div>
          <div class="p-4 space-y-3">
            <div class="h-4 w-3/4 rounded skeleton-pulse"></div>
            <div class="h-2 w-full rounded-full skeleton-pulse"></div>
          </div>
        </div>
      {/each}
    </div>
  {:else if rows.length === 0}
    <div
      class="rounded-2xl py-16 px-6 bg-onyx-surface/70 border border-onyx-border text-center space-y-3"
      data-testid="no-watches"
      role="status"
      aria-live="polite"
    >
      <p class="text-sm font-medium text-slate-300">No playlist watches yet.</p>
      <p class="text-xs text-slate-500 max-w-md mx-auto">
        Paste a playlist link above, or open one from the Music section and choose <strong class="text-slate-300">Watch</strong>.
      </p>
      <button
        type="button"
        class="mt-1 rounded-xl px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold cursor-pointer"
        onclick={() => navigate('/music')}
      >
        Browse Music
      </button>
    </div>
  {:else}
    <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 sm:gap-5" data-testid="watch-grid">
      {#each rows as row (row.id)}
        {@const showCover = Boolean(row.cover) && !box.brokenCovers[row.id]}
        <div
          class="group rounded-2xl overflow-hidden bg-onyx-surface border border-onyx-border/80 hover:border-indigo-500/80 shadow-md shadow-black/40 transition-colors flex flex-col {row.enabled
            ? ''
            : 'opacity-75'}"
          data-testid="watch-card"
          data-watch-id={row.id}
          data-enabled={row.enabled}
          data-busy={Boolean(busy[row.id])}
        >
          <div class="relative h-32 w-full bg-onyx-raised overflow-hidden">
            {#if showCover}
              <img
                class="w-full h-full object-cover poster-zoom"
                data-testid="watch-cover"
                src={row.cover}
                alt={`${row.name} cover`}
                onerror={() => (box.brokenCovers = { ...box.brokenCovers, [row.id]: true })}
              />
            {:else}
              <div
                class="w-full h-full bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
                data-testid="watch-cover-fallback"
                role="img"
                aria-label={`No artwork for ${row.name}`}
              >
                <span class="text-3xl font-black tracking-wider text-slate-500/80">{row.initials}</span>
              </div>
            {/if}
            <span
              class="absolute top-2.5 left-2.5 rounded-md bg-black/75 backdrop-blur-sm border border-white/10 px-2 py-0.5 text-[10px] font-semibold text-indigo-300"
              data-testid="watch-source"
            >
              {row.source}
            </span>
            <span
              class="absolute top-2.5 right-2.5 rounded-md bg-black/75 backdrop-blur-sm border border-white/10 px-2 py-0.5 text-[10px] font-mono font-semibold text-slate-300"
              data-testid="watch-interval"
            >
              every {row.interval}
            </span>
          </div>

          <div class="p-4 flex-1 flex flex-col gap-3">
            <h2 class="text-sm sm:text-base font-bold text-white group-hover:text-indigo-300 transition-colors truncate" data-testid="watch-title">
              {row.name}
            </h2>

            <div class="space-y-1.5">
              <div class="flex items-center justify-between text-xs">
                <span class="font-mono text-slate-300" data-testid="watch-progress-text">{row.done} / {row.total}</span>
                <span class="font-mono text-slate-500">{row.percent}%</span>
              </div>
              <div
                class="relative h-2 w-full rounded-full bg-onyx-obsidian overflow-hidden border border-onyx-border/60"
                data-testid="watch-progress"
                role="progressbar"
                aria-label={`${row.name} tracks downloaded`}
                aria-valuemin="0"
                aria-valuemax={row.total}
                aria-valuenow={row.done}
              >
                <div
                  class="block h-full rounded-full transition-[width] duration-300 {row.percent === 100 ? 'bg-emerald-500' : 'bg-indigo-500'}"
                  data-testid="watch-progress-fill"
                  style={`width: ${row.percent}%`}
                ></div>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
              <span data-testid="watch-checked">checked {row.checked}</span>
              {#if row.failed > 0}
                <span class="text-rose-300" data-testid="watch-failed">{row.failed} failed</span>
              {/if}
            </div>

            <div class="flex items-center justify-between gap-2 pt-3 border-t border-onyx-border/60 mt-auto">
              {#if !row.enabled}
                <span
                  class="inline-flex items-center rounded-md bg-amber-500/15 border border-amber-500/35 px-2 py-0.5 text-[11px] font-semibold text-amber-300"
                  data-testid="watch-frozen"
                >
                  Frozen
                </span>
              {:else}
                <span
                  class="inline-flex items-center rounded-md bg-emerald-500/15 border border-emerald-500/35 px-2 py-0.5 text-[11px] font-semibold text-emerald-300"
                  data-testid="watch-tracking"
                >
                  Tracking
                </span>
              {/if}
              {#if busy[row.id]}
                <span
                  class="w-3.5 h-3.5 rounded-full border-2 border-indigo-300 border-t-transparent animate-spin"
                  data-testid="watch-busy"
                  role="status"
                  aria-label={`${row.name} is busy`}
                ></span>
              {/if}
              {#if row.folder}
                <a
                  class="rounded-lg px-2 py-1 bg-onyx-raised hover:bg-onyx-border border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors"
                  href={row.folder}
                  data-testid="watch-open-library"
                  aria-label={`Open ${row.name} in the Library`}
                  onclick={(event: MouseEvent) => openInLibrary(row.folder, event)}
                >
                  Open in Library
                </a>
              {/if}

              <div class="flex items-center gap-2">
                <button
                  class="rounded-lg px-3 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-xs font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="watch-check"
                  aria-label={`Check ${row.name} now`}
                  disabled={!row.enabled || busy[row.id]}
                  onclick={row.checkClick}
                >
                  {busy[row.id] ? 'Checking...' : 'Check now'}
                </button>
                <button
                  class="rounded-lg px-3 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="watch-toggle"
                  aria-label={`${row.enabled ? 'Freeze' : 'Resume'} ${row.name}`}
                  disabled={busy[row.id]}
                  onclick={row.toggleClick}
                >
                  {row.enabled ? 'Freeze' : 'Resume'}
                </button>
                <button
                  class="rounded-lg px-3 py-1 bg-rose-500/10 hover:bg-rose-600 border border-rose-500/35 text-rose-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer"
                  type="button"
                  data-testid="watch-forget"
                  aria-label={`Forget ${row.name}`}
                  disabled={busy[row.id]}
                  onclick={row.forgetClick}
                >
                  Forget
                </button>
              </div>
            </div>
          </div>
        </div>
      {/each}
    </div>
  {/if}
</div>
