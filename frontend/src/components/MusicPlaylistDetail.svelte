<!-- An opened music folder: collection header, then a Spotify-style row list
     in the order the backend supplied. No player transport — the row actions
     are preview, download and a confirmed, recoverable delete. -->
<script lang="ts">
  import { api } from '../lib/api';
  import type { MusicDeletionPayload, MusicLibraryFolder, MusicLibraryPayload } from '../lib/api';
  import { askConfirmation, pushToast } from '../lib/stores/ui.svelte';
  import MusicSongRow from './MusicSongRow.svelte';

  interface Props {
    payload: MusicLibraryPayload;
    /** The tree tile for this folder, or null at the loose-song root. */
    folder: MusicLibraryFolder | null;
    onDeleted: (result: MusicDeletionPayload) => void;
    onCollectionDeleted: (result: MusicDeletionPayload) => void;
  }
  let { payload, folder, onDeleted, onCollectionDeleted }: Props = $props();

  const state = $state({ brokenCover: false, deleting: false });
  const name = $derived(folder?.name || payload.breadcrumb.at(-1)?.name || 'Music');
  // The tree tile carries no watch id, so the collection's own track rows are
  // the source of it: a watch files every track of a collection into its folder.
  const watchId = $derived(payload.songs.find((song) => song.watch_id > 0)?.watch_id ?? 0);
  // Only a folder that the tree identifies as a collection may be deleted as
  // one: a plain directory that happens to hold watched songs is not a watch.
  const canDeleteCollection = $derived(watchId > 0 && folder !== null && folder.kind !== 'folder');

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

  async function deleteCollection(): Promise<void> {
    if (state.deleting || !canDeleteCollection) return;
    const approved = await askConfirmation({
      id: `musicCollectionDelete:${watchId}`,
      title: 'Delete music collection',
      message: `Delete "${name}" and its files from the library? Monitoring stops and its exported playlist is moved to recoverable trash; files another collection still lists are kept.`,
      kind: 'danger',
      confirmLabel: 'Delete playlist',
    });
    if (!approved) return;
    state.deleting = true;
    try {
      onCollectionDeleted(await api.deleteMusicCollection({ watch_id: watchId, confirm: true }));
    } catch (failure) {
      pushToast({ message: `Delete failed: ${describe(failure)}`, kind: 'error' });
    } finally {
      state.deleting = false;
    }
  }
</script>

<section
  class="rounded-2xl bg-onyx-surface/80 border border-onyx-border/80 p-4 sm:p-5 flex flex-col gap-4"
  data-testid="music-playlist-detail"
  data-name={name}
>
  <header class="flex flex-wrap items-start gap-4">
    <div class="w-24 h-24 shrink-0 overflow-hidden rounded-xl border border-onyx-border/60 bg-onyx-raised">
      {#if folder?.cover && !state.brokenCover}
        <img
          class="w-full h-full object-cover"
          data-testid="music-playlist-cover"
          src={folder.cover}
          alt={`${name} cover`}
          onerror={() => (state.brokenCover = true)}
        />
      {:else}
        <div
          class="w-full h-full flex items-center justify-center bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70"
          data-testid="music-playlist-cover-fallback"
          role="img"
          aria-label={`No artwork for ${name}`}
        >
          <span class="text-2xl font-black text-slate-500/80">{initialsOf(name) || '?'}</span>
        </div>
      {/if}
    </div>
    <div class="min-w-0 flex-1 space-y-1.5">
      <p class="text-[10px] font-bold uppercase tracking-wider text-indigo-300">
        {folder?.kind === 'folder' ? 'Folder' : 'Playlist'}
      </p>
      <h2 class="text-lg sm:text-xl font-bold text-white truncate" data-testid="music-playlist-name">{name}</h2>
      <p class="text-[11px] text-slate-400" data-testid="music-playlist-meta">
        {payload.songs.length} {payload.songs.length === 1 ? 'track' : 'tracks'}
        {#if folder?.kind && folder.kind !== 'folder'} · {folder.kind}{/if}
      </p>
      {#if canDeleteCollection}
        <button
          class="rounded-lg px-3 py-1.5 bg-rose-500/10 hover:bg-rose-600 border border-rose-500/35 text-rose-300 hover:text-white text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50"
          type="button"
          data-testid="music-collection-delete"
          aria-label={`Delete playlist ${name}`}
          disabled={state.deleting}
          onclick={() => void deleteCollection()}
        >Delete playlist</button>
      {/if}
    </div>
  </header>

  <div class="overflow-x-auto">
    <table class="w-full border-collapse" data-testid="music-playlist-table" aria-label={`Tracks in ${name}`}>
      <thead>
        <tr class="border-b border-onyx-border text-left" data-testid="music-playlist-columns">
          <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">#</th>
          <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Title</th>
          <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Album</th>
          <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Added</th>
          <th class="py-2 pr-3 text-[10px] font-bold uppercase tracking-wider text-slate-500">Time</th>
          <th class="py-2" aria-label="Actions"></th>
        </tr>
      </thead>
      <tbody class="divide-y divide-onyx-border/60">
        {#each payload.songs as song, i (song.path || `${song.title}:${i}`)}
          <MusicSongRow {song} index={i + 1} {onDeleted} />
        {/each}
      </tbody>
    </table>
  </div>
  {#if payload.songs.length === 0}
    <p class="text-xs text-slate-400" data-testid="music-playlist-empty">No songs in this folder yet.</p>
  {/if}
</section>
