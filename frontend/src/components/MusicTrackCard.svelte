<!-- One music track, wherever it is listed: chart grid, search results or an
     opened collection. The art is the row's own album art; a missing image
     falls back to initials and never borrows a parent playlist's cover. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicTrackRow } from '../lib/api';
  import { pushToast } from '../lib/stores/ui.svelte';

  interface Props {
    track: MusicTrackRow;
    /** `row` packs the same actions into an inline collection track list. */
    variant?: 'grid' | 'row';
    /** Search results keep their historical test ids; charts and collection
     * track lists use the track-* ones. */
    testIdPrefix?: 'track' | 'search';
  }
  let { track, variant = 'grid', testIdPrefix = 'track' }: Props = $props();

  const state = $state({
    broken: false,
    downloading: false,
    error: null as string | null,
    preview: null as { url: string; reason: string } | null,
  });

  const hasCover = $derived(Boolean(track.cover) && !state.broken);
  // Zero duration means the source reported none: no empty badge over the art.
  const duration = $derived(durationLabel(track.duration_ms));
  const searchIds = $derived(testIdPrefix === 'search');
  const coverId = $derived(searchIds ? 'search-cover' : 'track-cover');
  const fallbackId = $derived(searchIds ? 'search-cover-fallback' : 'track-cover-fallback');
  const actionsId = $derived(searchIds ? 'search-track-actions' : 'track-actions');
  const downloadId = $derived(searchIds ? 'search-track-download' : 'track-download');
  const previewId = $derived(searchIds ? 'search-track-preview' : 'track-preview');
  const audioId = $derived(searchIds ? 'search-track-audio' : 'track-audio');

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

  function describe(failure: unknown): string {
    return failure instanceof Error ? failure.message : String(failure);
  }

  async function download(): Promise<void> {
    if (state.downloading) return;
    state.downloading = true;
    state.error = null;
    try {
      const result = await api.musicTrack({
        artist: track.artist,
        title: track.title,
        album: track.album,
        duration_ms: track.duration_ms,
        track_number: track.track_number ?? null,
        source: track.source,
        source_id: track.source_id,
        // The row's own catalogue identity: forwarded so the downloaded file
        // keeps its embedded cover art and album link.
        cover: track.cover,
        album_id: track.album_id,
      });
      if (result.status === 'downloaded') {
        pushToast({ message: `${track.artist} - ${track.title} is in the music library`, kind: 'info' });
      } else {
        state.error = result.reason ?? 'no matching audio';
        pushToast({ message: state.error, kind: 'error' });
      }
    } catch (failure) {
      state.error = describe(failure);
      pushToast({ message: state.error, kind: 'error' });
    } finally {
      state.downloading = false;
    }
  }

  async function hear(): Promise<void> {
    try {
      const result = await api.musicPreview({
        artist: track.artist,
        title: track.title,
        album: track.album,
        duration_ms: track.duration_ms,
        source: track.source,
        source_id: track.source_id,
      });
      // Ready plays; unavailable says why on this row. Neither status is a
      // failed request, so the download action beside it stays usable.
      state.preview =
        result.status === 'ready' && result.url
          ? { url: result.url, reason: '' }
          : { url: '', reason: result.reason || 'no preview came back for this track' };
    } catch (failure) {
      state.preview = { url: '', reason: describe(failure) };
    }
  }
</script>

<div
  class="flex h-full flex-col gap-2 {variant === 'row' ? 'w-full max-w-md' : 'group'}"
  data-testid="music-track-card"
  data-source={track.source}
  data-variant={variant}
  data-kind="track"
>
  <div class="relative aspect-square w-full overflow-hidden rounded-xl border border-onyx-border/60">
    {#if hasCover}
      <img
        class="w-full h-full object-cover poster-zoom"
        data-testid={coverId}
        src={track.cover}
        alt={`${track.title} album cover`}
        onerror={() => (state.broken = true)}
      />
    {:else}
      <div
        class="w-full h-full bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
        data-testid={fallbackId}
        role="img"
        aria-label={`No artwork for ${track.title}`}
      >
        <span class="text-2xl font-black tracking-wider text-slate-500/80">{initialsOf(track.title)}</span>
      </div>
    {/if}
    {#if duration}
      <span
        class="absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 text-[10px] font-mono text-slate-200"
        data-testid="track-duration"
      >
        {duration}
      </span>
    {/if}
  </div>

  <div class="space-y-0.5">
    <h3 class="text-xs sm:text-sm font-semibold text-white group-hover:text-indigo-300 transition-colors truncate" data-testid="track-title">
      {track.title}
    </h3>
    <p class="text-[11px] text-slate-400 truncate" data-testid="track-artist">
      {track.artist}{track.album ? ` · ${track.album}` : ''}
    </p>
  </div>

  {#if state.error}
    <p class="text-[11px] text-rose-300" data-testid="track-action-error" role="status">
      {state.error}
    </p>
  {/if}

  <div class="mt-auto flex flex-col gap-1" data-testid={actionsId}>
    <button
      class="w-fit rounded-lg px-2.5 py-1 bg-indigo-600/20 hover:bg-indigo-600/40 border border-indigo-500/35 text-indigo-200 text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
      type="button"
      data-testid={downloadId}
      aria-label={`Download ${track.title}`}
      disabled={state.downloading}
      onclick={() => void download()}
    >
      {state.downloading ? 'Downloading…' : 'Download'}
    </button>
    <button
      class="w-fit rounded-lg px-2.5 py-1 bg-onyx-raised hover:bg-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
      type="button"
      data-testid={previewId}
      aria-label={`Hear ${track.title} before downloading`}
      title="Play a short clip of the audio this row would download"
      onclick={() => void hear()}
    >
      Hear it
    </button>
    {#if state.preview?.url}
      <audio
        class="w-full h-8"
        controls
        preload="none"
        src={state.preview.url}
        data-testid={audioId}
        aria-label={`Preview of ${track.title}`}
      ></audio>
    {:else if state.preview}
      <p class="text-[11px] text-slate-500" data-testid="preview-unavailable" role="status">
        {state.preview.reason}
      </p>
    {/if}
  </div>
</div>
