<!-- A chart collection card is a pointer to a real Deezer playlist or album,
     not a pre-baked track list. Opening it reads the collection's own tracks
     inline. Existing watches are marked here so nobody adds the same link
     twice. -->
<script lang="ts">
  import type { MusicPlaylistRow } from '../lib/api';
  import { navigate } from '../lib/router.svelte';
  import { watches } from '../lib/stores/playlists.svelte';

  interface Props {
    collection: MusicPlaylistRow;
    onOpen: () => void;
  }
  let { collection, onOpen }: Props = $props();

  let broken = $state(false);
  // The count the source reported (a card's nb_tracks) or a full read's
  // length. 0/absent means the source said nothing: the card then shows the
  // source alone, never a "0 tracks" or "list still loading" placeholder.
  const trackCount = $derived(Number(collection.track_count) || 0);
  const watching = $derived(
    watches().find(
      (row) =>
        row.ref === collection.playlist_id ||
        (Boolean(collection.url) && row.url === collection.url),
    ),
  );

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
</script>

<div
  class="group rounded-2xl bg-onyx-surface border border-onyx-border/80 hover:border-indigo-500/80 transition-colors overflow-hidden flex flex-col gap-3 p-4"
  data-testid="music-collection-card"
  data-playlist-id={collection.playlist_id}
  data-kind={collection.kind}
>
  <button
    class="flex w-full items-start gap-3 text-left cursor-pointer"
    type="button"
    data-testid="collection-open"
    aria-label={`Open ${collection.name}`}
    onclick={onOpen}
  >
    {#if collection.cover && !broken}
      <img
        class="h-16 w-16 shrink-0 rounded-lg object-cover poster-zoom"
        data-testid="playlist-cover"
        src={collection.cover}
        alt={`${collection.name} cover`}
        onerror={() => (broken = true)}
      />
    {:else}
      <div
        class="h-16 w-16 shrink-0 rounded-lg bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70 flex items-center justify-center"
        data-testid="playlist-cover-fallback"
        role="img"
        aria-label={`No artwork for ${collection.name}`}
      >
        <span class="text-xl font-black text-slate-500/80">{initialsOf(collection.name)}</span>
      </div>
    {/if}
    <div class="min-w-0 space-y-1">
      <h3 class="text-sm font-bold text-white group-hover:text-indigo-300 transition-colors truncate" data-testid="playlist-title">
        {collection.name}
      </h3>
      <p class="text-[11px] text-slate-400" data-testid="playlist-meta">
        {sourceLabel(collection.source)}{#if trackCount > 0}<span data-testid="playlist-track-count"> · {trackCount} tracks</span>{/if}
      </p>
      <span class="text-[11px] text-indigo-300">Open tracks</span>
    </div>
  </button>
  {#if watching}
    <!-- A watched card says so with the counts the watch actually has; without
         it a person adds the same collection again and meets a duplicate. -->
    <button
      class="w-fit rounded-full px-2 py-0.5 bg-emerald-600/25 border border-emerald-500/40 text-emerald-200 text-[10px] font-semibold transition-colors cursor-pointer"
      type="button"
      data-testid="watched-badge"
      aria-label={`${collection.name} is watched: ${watching.done} of ${watching.track_count} tracks downloaded`}
      title="Already watched: open the watch in Playlist watches"
      onclick={() => navigate('/playlists')}
    >
      Watched · {watching.done}/{watching.track_count} downloaded{watching.enabled === 0 ? ' · paused' : ''}
    </button>
  {/if}
</div>
