<!-- One discovery track in the shared Spotify-style row table used by the
     collection detail and pasted-link views: #, the row's own 40px cover art
     (initials when it has none, never another track's picture), title with
     artist, Album, Time, and inline Preview plus Download (or an In Library
     pill once the track is owned). A download forwards the row's own cover
     and album_id so the file keeps its embedded artwork. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicTrackRow } from '../lib/api';
  import { pushToast } from '../lib/stores/ui.svelte';

  interface Props {
    track: MusicTrackRow;
    /** Position in the list the row came from; the row's own order wins. */
    index: number;
    /** An owned track shows its In Library pill instead of Download. */
    owned?: boolean;
  }
  let { track, index, owned = false }: Props = $props();

  const state = $state({
    brokenCover: false,
    downloading: false,
    downloaded: false,
    preview: null as { url: string; reason: string } | null,
  });

  const number = $derived(track.order ?? index);
  const hasCover = $derived(Boolean(track.cover) && !state.brokenCover);
  const inLibrary = $derived(owned || state.downloaded);
  const duration = $derived(durationLabel(track.duration_ms ?? 0));

  function durationLabel(ms: number): string {
    const seconds = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    if (seconds === 0) return '';
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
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
      state.preview =
        result.status === 'ready' && result.url
          ? { url: result.url, reason: '' }
          : { url: '', reason: result.reason || 'no preview came back for this track' };
    } catch (failure) {
      state.preview = { url: '', reason: describe(failure) };
    }
  }

  async function download(): Promise<void> {
    if (state.downloading || inLibrary) return;
    state.downloading = true;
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
        state.downloaded = true;
        pushToast({ message: `${track.artist} - ${track.title} is in the music library`, kind: 'info' });
      } else {
        pushToast({ message: result.reason || 'no matching audio', kind: 'error' });
      }
    } catch (failure) {
      pushToast({ message: describe(failure), kind: 'error' });
    } finally {
      state.downloading = false;
    }
  }
</script>

<tr data-testid="discovery-track-row" data-source={track.source} data-source-id={track.source_id}>
  <td class="py-2 pr-3 text-xs font-mono text-slate-500 align-middle" data-testid="discovery-track-number">
    {number}
  </td>
  <td class="py-2 pr-3 align-middle">
    <div class="flex items-center gap-3 min-w-0">
      <div class="w-10 h-10 shrink-0 overflow-hidden rounded-lg border border-onyx-border/60 bg-onyx-raised">
        {#if hasCover}
          <img
            class="w-full h-full object-cover"
            data-testid="discovery-track-cover"
            src={track.cover}
            alt={`Cover for ${track.title}`}
            loading="lazy"
            onerror={() => (state.brokenCover = true)}
          />
        {:else}
          <div
            class="w-full h-full flex items-center justify-center bg-gradient-to-br from-slate-800 to-indigo-950/70"
            data-testid="discovery-track-cover-fallback"
            role="img"
            aria-label={`No artwork for ${track.title}`}
          >
            <span class="text-sm font-black text-slate-500/80">{initialsOf(track.title) || '?'}</span>
          </div>
        {/if}
      </div>
      <div class="min-w-0">
        <span class="block text-xs sm:text-sm font-semibold text-white truncate" data-testid="discovery-track-title">
          {track.title}
        </span>
        <span class="block text-[11px] text-slate-500 truncate" data-testid="discovery-track-artist">
          {track.artist}
        </span>
      </div>
    </div>
  </td>
  <td class="py-2 pr-3 text-xs text-slate-400 align-middle" data-testid="discovery-track-album">
    {track.album || '-'}
  </td>
  <td class="py-2 pr-3 text-xs text-slate-400 font-mono whitespace-nowrap align-middle" data-testid="discovery-track-time">
    {duration}
  </td>
  <td class="py-2 align-middle">
    <div class="flex flex-wrap items-center justify-end gap-1.5">
      <button
        class="rounded-lg px-2 py-1 bg-onyx-raised hover:bg-onyx-border border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
        type="button"
        data-testid="discovery-track-preview"
        aria-label={`Preview ${track.title}`}
        onclick={() => void hear()}
      >Preview</button>
      {#if inLibrary}
        <span
          class="inline-flex items-center rounded-full px-2 py-0.5 bg-emerald-600/25 border border-emerald-500/40 text-emerald-200 text-[10px] font-semibold"
          data-testid="discovery-track-in-library"
        >
          In Library
        </span>
      {:else}
        <button
          class="rounded-lg px-2 py-1 bg-indigo-600/20 hover:bg-indigo-600 border border-indigo-500/35 text-indigo-200 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
          type="button"
          data-testid="discovery-track-download"
          aria-label={`Download ${track.title}`}
          disabled={state.downloading}
          onclick={() => void download()}
        >{state.downloading ? 'Downloading...' : 'Download'}</button>
      {/if}
    </div>
    {#if state.preview?.url}
      <audio
        class="w-full h-8 mt-1"
        controls
        preload="none"
        src={state.preview.url}
        data-testid="discovery-track-audio"
        aria-label={`Preview of ${track.title}`}
      ></audio>
    {:else if state.preview}
      <p class="text-[11px] text-slate-500 mt-1" data-testid="discovery-track-preview-unavailable" role="status">
        {state.preview.reason}
      </p>
    {/if}
  </td>
</tr>
