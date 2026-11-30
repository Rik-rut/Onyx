<!-- The Music filter's folder-first view. The router's `folder` query is the
     only navigation state, so drill-down survives reload and Back/Forward. -->
<script lang="ts">
  import type { MusicDeletionPayload, MusicLibraryFolder, MusicLibraryPayload } from '../lib/api';
  import { navigate, pathFor, route } from '../lib/router.svelte';
  import {
    invalidateMusicTree,
    loadMusicTree,
    musicTree,
    musicTreeError,
    musicTreeLoading,
  } from '../lib/stores/library.svelte';
  import { pushToast } from '../lib/stores/ui.svelte';
  import MusicPlaylistDetail from './MusicPlaylistDetail.svelte';

  const folder = $derived(route()?.params?.folder ?? '');
  // An older backend (or a cached SPA talking to one) can answer this route
  // with a plain library payload. Treat every section as optional so the
  // Music view degrades to empty groups instead of breaking the shell.
  const raw = $derived(musicTree() as Partial<MusicLibraryPayload> | null);
  const payload: MusicLibraryPayload | null = $derived(
    raw
      ? {
          folder: raw.folder ?? '',
          breadcrumb: raw.breadcrumb ?? [],
          folders: raw.folders ?? [],
          songs: raw.songs ?? [],
        }
      : null,
  );
  const loading = $derived(musicTreeLoading());
  const error = $derived(musicTreeError());
  type DeletionTone = 'info' | 'success' | 'error';
  const view = $state({
    notice: '',
    noticeTone: 'success' as DeletionTone,
    brokenFolders: {} as Record<string, boolean>,
  });

  // The Library's search box writes `q` to the address; the tree reads it from
  // there, so filtering is shared with every other router state and survives
  // reload and Back/Forward.
  const query = $derived((route()?.params?.q ?? '').trim().toLowerCase());
  const visible: MusicLibraryPayload | null = $derived(
    !payload || !query
      ? payload
      : {
          ...payload,
          folders: payload.folders.filter((item) => item.name.toLowerCase().includes(query)),
          songs: payload.songs.filter((song) =>
            [song.title, song.artist, song.album, song.name, song.watch_name].some((value) =>
              (value || '').toLowerCase().includes(query),
            ),
          ),
        },
  );

  // A deep link opens a folder without first visiting its parent, so the tile
  // is not in this payload. Reconstruct the header from the folder's own rows
  // and breadcrumb rather than depending on a click that never happened. Where
  // songs name more than one watch, no single collection can be claimed.
  const currentFolder: MusicLibraryFolder | null = $derived.by(() => {
    if (!payload || !payload.folder) return null;
    const tile = payload.folders.find((item) => item.path === payload.folder);
    if (tile) return tile;
    const watchIds = [...new Set(payload.songs.map((song) => song.watch_id).filter((id) => id > 0))];
    const watchId = watchIds.length === 1 ? watchIds[0] : 0;
    return {
      name: payload.breadcrumb.at(-1)?.name ?? payload.folder.split('/').at(-1) ?? payload.folder,
      path: payload.folder,
      cover: payload.songs.find((song) => song.cover)?.cover ?? '',
      song_count: payload.songs.length,
      kind: watchId > 0 ? 'playlist' : 'folder',
      watch_id: watchId,
    };
  });

  $effect(() => {
    const target = folder;
    void loadMusicTree(target);
  });

  function goToFolder(path: string): void {
    const q = route()?.params?.q ?? '';
    navigate(pathFor('library', { q, kind: 'music', folder: path }));
  }

  function noticeOf(result: MusicDeletionPayload): string {
    const lines: string[] = [];
    if (result.trashed.length) lines.push(`Moved to trash: ${result.trashed.join(', ')}`);
    if (result.kept_shared.length) {
      lines.push(`Kept in another collection: ${result.kept_shared.join(', ')}`);
    }
    if (result.left_on_disk.length) lines.push(`Left on disk: ${result.left_on_disk.join(', ')}`);
    return lines.length ? lines.join(' · ') : result.reason || 'Deletion finished';
  }

  function report(result: MusicDeletionPayload): void {
    const message = noticeOf(result);
    // deleted: false is a refusal: the file stayed put and the collection still
    // lists it. Never paint that as a success, even when no kept/left bucket is
    // populated to downgrade it to an informational toast.
    const tone: DeletionTone =
      result.deleted === false
        ? 'error'
        : result.kept_shared.length || result.left_on_disk.length
          ? 'info'
          : 'success';
    view.notice = message;
    view.noticeTone = tone;
    pushToast({ message, kind: tone });
  }

  function songDeleted(result: MusicDeletionPayload): void {
    report(result);
    // The tree cache has no TTL: drop it before re-reading this folder so a
    // tombstoned membership disappears even when the shared audio stays.
    invalidateMusicTree();
    void loadMusicTree(folder);
  }

  function collectionDeleted(result: MusicDeletionPayload): void {
    report(result);
    invalidateMusicTree();
    goToFolder('');
  }

  function initialsOf(text: string): string {
    return text
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]?.toUpperCase() ?? '')
      .join('');
  }
</script>

<section class="flex flex-col gap-5" data-testid="music-library-tree" data-folder={folder}>
  {#if view.notice}
    <p
      class="rounded-xl px-4 py-3 text-xs {view.noticeTone === 'error'
        ? 'bg-rose-950/40 border border-rose-800/50 text-rose-300'
        : 'bg-emerald-950/40 border border-emerald-700/50 text-emerald-200'}"
      role="status"
      data-testid="music-deletion-notice"
      data-tone={view.noticeTone}
    >{view.notice}</p>
  {/if}
  {#if error}
    <p
      class="rounded-xl px-4 py-3 bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs"
      role="status"
      data-testid="music-tree-error"
    >Music folders could not be read: {error}</p>
  {/if}
  {#if loading && !payload}
    <p class="text-xs text-indigo-300" role="status" data-testid="music-tree-loading">Reading music folders…</p>
  {/if}

  {#if visible}
    <nav class="flex flex-wrap items-center gap-1.5" aria-label="Music folders" data-testid="music-breadcrumb">
      {#each visible.breadcrumb as crumb, i (crumb.path)}
        {#if i > 0}<span class="text-slate-600" aria-hidden="true">/</span>{/if}
        <button
          class="rounded-lg px-2 py-1 text-xs font-semibold transition-colors cursor-pointer {i === visible.breadcrumb.length - 1
            ? 'bg-indigo-600/20 text-indigo-200'
            : 'text-slate-400 hover:text-white'}"
          type="button"
          data-testid="music-breadcrumb-crumb"
          onclick={() => goToFolder(crumb.path)}
        >{crumb.name}</button>
      {/each}
    </nav>

    {#if visible.folders.length > 0}
      <div
        class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4 sm:gap-5"
        data-testid="music-folder-grid"
      >
        {#each visible.folders as item (item.path)}
          <button
            class="group rounded-2xl overflow-hidden bg-onyx-surface border border-onyx-border/80 flex flex-col text-left shadow-md shadow-black/40 transition-colors hover:border-indigo-500/80 cursor-pointer"
            type="button"
            data-testid="music-folder"
            data-name={item.name}
            data-path={item.path}
            onclick={() => goToFolder(item.path)}
          >
            <div class="relative w-full aspect-square bg-onyx-raised overflow-hidden">
              {#if item.cover && !view.brokenFolders[item.path]}
                <img
                  class="w-full h-full object-cover poster-zoom"
                  data-testid="music-folder-cover"
                  src={item.cover}
                  alt={`Cover for ${item.name}`}
                  loading="lazy"
                  onerror={() => (view.brokenFolders = { ...view.brokenFolders, [item.path]: true })}
                />
              {:else}
                <div
                  class="w-full h-full flex items-center justify-center bg-gradient-to-br from-slate-800 via-onyx-surface to-indigo-950/70"
                  data-testid="music-folder-cover-fallback"
                  role="img"
                  aria-label={`No artwork for ${item.name}`}
                >
                  <span class="text-3xl font-black tracking-wider text-slate-500/80">{initialsOf(item.name) || '?'}</span>
                </div>
              {/if}
            </div>
            <div class="p-3.5 space-y-1">
              <h3 class="text-xs sm:text-sm font-bold text-white truncate group-hover:text-indigo-300" data-testid="music-folder-name">
                {item.name}
              </h3>
              <p class="text-[11px] text-slate-400" data-testid="music-folder-count">
                {item.song_count} {item.song_count === 1 ? 'track' : 'tracks'}
              </p>
            </div>
          </button>
        {/each}
      </div>
    {/if}

    <MusicPlaylistDetail
      payload={visible}
      folder={currentFolder}
      onDeleted={songDeleted}
      onCollectionDeleted={collectionDeleted}
    />
  {/if}
</section>
