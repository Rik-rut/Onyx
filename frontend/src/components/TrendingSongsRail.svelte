<!-- Discover's one music rail: chart tracks with their own square album art
     and the same preview/download actions the Music page uses.  It never uses
     a movie PosterCard, and it never navigates to a detail page. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicTrackRow } from '../lib/api';
  import { navigate } from '../lib/router.svelte';

  let {
    tracks = [],
    error = '',
    retrying = false,
    onRetry = () => {},
  }: {
    tracks?: MusicTrackRow[];
    error?: string;
    retrying?: boolean;
    onRetry?: () => void;
  } = $props();

  const viewAllPath = '/music?tab=songs';

  const previews = $state<Record<string, { url: string; reason: string }>>({});
  const busy = $state<Record<string, boolean>>({});
  const broken = $state<Record<string, boolean>>({});

  function key(row: MusicTrackRow): string {
    return `${row.source}-${row.source_id || row.title}`;
  }

  function initialsOf(text: string): string {
    return text
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? '')
      .join('');
  }

  function durationLabel(ms: number): string {
    const seconds = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    if (seconds === 0) return '';
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  }

  function hasCover(row: MusicTrackRow): boolean {
    return !broken[key(row)] && typeof row.cover === 'string' && row.cover.trim() !== '';
  }

  async function preview(row: MusicTrackRow): Promise<void> {
    const id = key(row);
    busy[id] = true;
    try {
      const result = await api.musicPreview({
        artist: row.artist,
        title: row.title,
        album: row.album,
        duration_ms: row.duration_ms,
        source: row.source,
        source_id: row.source_id,
      });
      previews[id] =
        result.status === 'ready' && result.url
          ? { url: result.url, reason: '' }
          : { url: '', reason: result.reason || 'no preview came back for this track' };
    } catch (failure) {
      previews[id] = {
        url: '',
        reason: failure instanceof Error ? failure.message : String(failure),
      };
    } finally {
      busy[id] = false;
    }
  }

  async function download(row: MusicTrackRow): Promise<void> {
    const id = key(row);
    busy[id] = true;
    try {
      const result = await api.musicTrack({
        artist: row.artist,
        title: row.title,
        album: row.album,
        duration_ms: row.duration_ms,
        track_number: row.track_number ?? null,
        source: row.source,
        source_id: row.source_id,
        // The row's own catalogue identity: forwarded so the downloaded file
        // keeps its embedded cover art and album link.
        cover: row.cover,
        album_id: row.album_id,
      });
      previews[id] = {
        url: '',
        reason: result.status === 'downloaded' ? `Downloaded ${row.title}` : result.reason ?? 'Download failed',
      };
    } catch (failure) {
      previews[id] = {
        url: '',
        reason: failure instanceof Error ? failure.message : String(failure),
      };
    } finally {
      busy[id] = false;
    }
  }

  function viewAll(event: MouseEvent): void {
    event.preventDefault();
    navigate(viewAllPath);
  }
</script>

{#if tracks.length || error}
  <section
    class="flex flex-col"
    data-testid="media-rail"
    data-rail="Trending Songs"
    aria-label="Trending Songs"
  >
    <div class="flex flex-col gap-3" data-testid="music-rail">
      <div class="flex items-center justify-between gap-3">
        <div class="flex items-center gap-2.5 min-w-0">
          <h2 class="text-base sm:text-lg font-bold text-white tracking-tight truncate">Trending Songs</h2>
          <a
            href={viewAllPath}
            class="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 bg-onyx-surface hover:bg-onyx-raised border border-onyx-border text-[11px] font-semibold text-slate-300 hover:text-white transition-colors shrink-0"
            data-testid="music-view-all"
            aria-label="View all Trending Songs"
            onclick={viewAll}
          >
            <span>View all</span>
            <svg aria-hidden="true" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M9 5l7 7-7 7" />
            </svg>
          </a>
        </div>
      </div>
  
      {#if error}
        <div
          class="rounded-xl px-3 py-2 bg-amber-500/10 border border-amber-700/40 flex flex-wrap items-center gap-3"
          data-testid="music-rail-error"
          role="status"
          aria-live="polite"
        >
          <p class="text-xs text-amber-300">Trending songs are unavailable right now.</p>
          <p class="text-[11px] text-slate-400" data-testid="music-rail-error-message">{error}</p>
          <button
            class="rounded-lg px-3 py-1 bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold transition-colors cursor-pointer"
            type="button"
            data-testid="music-retry"
            disabled={retrying}
            onclick={() => onRetry()}
          >
            {retrying ? 'Retrying…' : 'Retry songs'}
          </button>
        </div>
      {/if}
  
      <div class="rail-fade no-scrollbar flex items-start gap-3.5 sm:gap-4 overflow-x-auto pb-2">
        {#each tracks as row (key(row))}
          <article
            class="w-36 sm:w-40 shrink-0 rounded-xl border border-onyx-border/70 bg-onyx-surface/80 p-2.5 flex flex-col gap-2"
            data-testid="music-track-card"
            data-source-id={row.source_id}
            data-title={row.title}
          >
            <div class="w-full aspect-square overflow-hidden rounded-lg bg-onyx-raised relative">
              {#if hasCover(row)}
                <img
                  src={row.cover}
                  alt={`${row.title} cover`}
                  class="w-full h-full object-cover"
                  data-testid="track-cover"
                  onerror={() => (broken[key(row)] = true)}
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
              {#if durationLabel(row.duration_ms)}
                <span class="absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 text-[10px] font-mono text-slate-200" data-testid="track-duration">
                  {durationLabel(row.duration_ms)}
                </span>
              {/if}
            </div>
            <div class="space-y-0.5">
              <h3 class="text-xs sm:text-sm font-semibold text-white truncate" data-testid="track-title">{row.title}</h3>
              <p class="text-[11px] text-slate-400 truncate" data-testid="track-artist">
                {row.artist}{row.album ? ` · ${row.album}` : ''}
              </p>
            </div>
            <div class="mt-auto flex flex-col gap-1" data-testid="track-actions">
              <button
                class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer"
                type="button"
                data-testid="track-download"
                aria-label={`Download ${row.title}`}
                disabled={busy[key(row)]}
                onclick={() => void download(row)}
              >
                Download
              </button>
              <button
                class="w-fit rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
                type="button"
                data-testid="track-preview"
                aria-label={`Hear ${row.title} before downloading`}
                disabled={busy[key(row)]}
                onclick={() => void preview(row)}
              >
                Hear it
              </button>
              {#if previews[key(row)]?.url}
                <audio
                  class="w-full h-8"
                  controls
                  preload="none"
                  src={previews[key(row)].url}
                  data-testid="track-audio"
                  aria-label={`Preview of ${row.title}`}
                ></audio>
              {:else if previews[key(row)]}
                <p class="text-[11px] text-slate-400" data-testid="preview-unavailable" role="status">
                  {previews[key(row)].reason}
                </p>
              {/if}
            </div>
          </article>
        {/each}
      </div>
    </div>
  </section>
{/if}
