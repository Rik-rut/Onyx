<!-- One downloaded track in the folder-first Library's row table. Its cover is
     its own (embedded picture first, then the stored URL), and initials appear
     only when this row has no art — never another song's picture. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { LibraryMusic, MusicDeletionPayload } from '../lib/api';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';

  interface Props {
    song: LibraryMusic;
    /** Playlist position; loose songs carry no number of their own. */
    index: number;
    /** The parent owns the tree cache: it invalidates and reloads after any
     * answered deletion, including a shared file whose membership changed. */
    onDeleted: (result: MusicDeletionPayload) => void;
  }
  let { song, index, onDeleted }: Props = $props();

  const state = $state({
    brokenCover: false,
    deleting: false,
    downloading: false,
    preview: null as { url: string; reason: string } | null,
  });

  const hasCover = $derived(Boolean(song.cover) && !state.brokenCover);
  const duration = $derived(durationLabel(song.duration_ms ?? 0));

  // Older tree payloads carry no added-at field; the column stays honestly
  // empty rather than claiming a date the backend never supplied.
  type DatedTrack = LibraryMusic & {
    created_at?: string | number | null;
    added_at?: string | number | null;
  };
  const dated = $derived(song as DatedTrack);
  const added = $derived(formatAdded(dated.added_at ?? dated.created_at));

  function formatAdded(value: string | number | null | undefined): string {
    if (value === null || value === undefined || value === '') return '—';
    const stamp = new Date(typeof value === 'number' ? (value < 1e11 ? value * 1000 : value) : value);
    return Number.isNaN(stamp.getTime()) ? '—' : stamp.toLocaleDateString();
  }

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

  async function deleteSong(): Promise<void> {
    if (state.deleting) return;
    const approved = await askConfirmation({
      id: `musicSongDelete:${song.path}`,
      title: 'Delete song from library',
      message: `Delete "${song.title}" by ${song.artist} from the library? The audio moves to recoverable trash unless another collection still lists it.`,
      kind: 'danger',
      confirmLabel: 'Delete',
    });
    if (!approved) return;
    state.deleting = true;
    try {
      // A file a collection owns must name that collection: the server refuses
      // a path-only delete because it cannot tell which membership to drop.
      // A loose file in the music root has no membership and is path-only.
      const body =
        song.watch_id > 0
          ? { path: song.path, watch_id: song.watch_id, confirm: true as const }
          : { path: song.path, confirm: true as const };
      onDeleted(await api.deleteMusicSong(body));
    } catch (failure) {
      pushToast({ message: `Delete failed: ${describe(failure)}`, kind: 'error' });
    } finally {
      state.deleting = false;
    }
  }

  async function hear(): Promise<void> {
    try {
      const result = await api.musicPreview({
        artist: song.artist,
        title: song.title,
        album: song.album,
        duration_ms: song.duration_ms,
        source: song.source,
        source_id: song.source_id,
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
    if (state.downloading) return;
    state.downloading = true;
    try {
      const result = await api.musicTrack({
        artist: song.artist,
        title: song.title,
        album: song.album,
        duration_ms: song.duration_ms,
        track_number: song.track_number || null,
        source: song.source,
        source_id: song.source_id,
      });
      pushToast({
        message:
          result.status === 'downloaded'
            ? `${song.artist} - ${song.title} is in the music library`
            : result.reason || 'no matching audio',
        kind: result.status === 'downloaded' ? 'info' : 'error',
      });
    } catch (failure) {
      pushToast({ message: describe(failure), kind: 'error' });
    } finally {
      state.downloading = false;
    }
  }
</script>

<tr data-testid="music-song-row" data-title={song.title}>
  <td class="py-2 pr-3 text-xs font-mono text-slate-500 align-middle" data-testid="music-song-number">
    {index}
  </td>
  <td class="py-2 pr-3 align-middle">
    <div class="flex items-center gap-3 min-w-0">
      <div class="w-10 h-10 shrink-0 overflow-hidden rounded-lg border border-onyx-border/60 bg-onyx-raised">
        {#if hasCover}
          <img
            class="w-full h-full object-cover"
            data-testid="music-song-cover"
            src={song.cover}
            alt={`Cover for ${song.title}`}
            loading="lazy"
            onerror={() => (state.brokenCover = true)}
          />
        {:else}
          <div
            class="w-full h-full flex items-center justify-center bg-gradient-to-br from-slate-800 to-indigo-950/70"
            data-testid="music-song-cover-fallback"
            role="img"
            aria-label={`No artwork for ${song.title}`}
          >
            <span class="text-sm font-black text-slate-500/80">{initialsOf(song.title) || '?'}</span>
          </div>
        {/if}
      </div>
      <div class="min-w-0">
        <span class="block text-xs sm:text-sm font-semibold text-white truncate" data-testid="music-song-title">
          {song.title}{song.artist ? ` — ${song.artist}` : ''}
        </span>
        {#if song.watch_name}
          <span class="block text-[11px] text-slate-500 truncate" data-testid="music-song-playlist">
            {song.watch_name}
          </span>
        {/if}
      </div>
    </div>
  </td>
  <td class="py-2 pr-3 text-xs text-slate-400 align-middle" data-testid="music-song-album">
    {song.album || '—'}
  </td>
  <td class="py-2 pr-3 text-xs text-slate-400 font-mono whitespace-nowrap align-middle" data-testid="music-song-added">
    {added}
  </td>
  <td class="py-2 pr-3 text-xs text-slate-400 font-mono whitespace-nowrap align-middle" data-testid="music-song-time">
    {duration || '—'}
  </td>
  <td class="py-2 align-middle">
    <div class="flex flex-wrap items-center justify-end gap-1.5">
      <button
        class="rounded-lg px-2 py-1 bg-onyx-raised hover:bg-onyx-border border border-onyx-border text-slate-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer"
        type="button"
        data-testid="music-song-preview"
        aria-label={`Hear ${song.title} before downloading`}
        onclick={() => void hear()}
      >Hear it</button>
      <button
        class="rounded-lg px-2 py-1 bg-indigo-600/20 hover:bg-indigo-600 border border-indigo-500/35 text-indigo-200 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
        type="button"
        data-testid="music-song-download"
        aria-label={`Download ${song.title}`}
        disabled={state.downloading}
        onclick={() => void download()}
      >{state.downloading ? 'Downloading…' : 'Download'}</button>
      <button
        class="rounded-lg px-2 py-1 bg-rose-500/10 hover:bg-rose-600 border border-rose-500/35 text-rose-300 hover:text-white text-[11px] font-semibold transition-colors cursor-pointer disabled:opacity-50"
        type="button"
        data-testid="music-song-delete"
        aria-label={`Delete ${song.title}`}
        disabled={state.deleting}
        onclick={() => void deleteSong()}
      >Delete</button>
    </div>
    {#if state.preview?.url}
      <audio
        class="w-full h-8 mt-1"
        controls
        preload="none"
        src={state.preview.url}
        data-testid="music-song-audio"
        aria-label={`Preview of ${song.title}`}
      ></audio>
    {:else if state.preview}
      <p class="text-[11px] text-slate-500 mt-1" data-testid="music-song-preview-unavailable" role="status">
        {state.preview.reason}
      </p>
    {/if}
  </td>
</tr>
