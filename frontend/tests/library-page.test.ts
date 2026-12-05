import { flushSync } from 'svelte';
import { expect, test } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import LibraryPage from '../src/components/LibraryPage.svelte';
import { currentPath, navigate, route } from '../src/lib/router.svelte';
import { formatBytes, libraryBadgeLabel } from '../src/lib/api';
import type { MusicDeletionPayload, MusicLibraryPayload } from '../src/lib/api';
import { answerConfirmation, clearToasts, confirmation, toasts } from '../src/lib/stores/ui.svelte';
import { invalidate, invalidateMusicTree, isCached, libraryCount, seededTitles } from '../src/lib/stores/library.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries: number = 24) => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    if (done()) return;
    await flush();
  }
};

const respond = (payload: unknown) => ({
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify(payload),
});

// Downloaded tracks ride in the same payload; empty by default so the
// movie/tv assertions above stay about movies and TV shows.
let musicRows: Array<Record<string, unknown>> = [];

// The folder tree is read from its own endpoint. A null override lets a test
// fall back to this fixture; a deletion test swaps in a different result.
const folderRow = {
  name: 'Late Night',
  path: 'Late Night',
  cover: '/api/library/music/cover?path=Late%20Night%2F01%20-%20Woken.m4a',
  song_count: 2,
  kind: 'playlist',
  watch_id: 7,
};
const collectedSong = {
  name: 'Aurora - Singles',
  title: 'Woken',
  artist: 'Aurora',
  album: 'Singles',
  track_number: 1,
  year: null,
  path: 'Late Night/01 - Woken.m4a',
  file_count: 1,
  size_mb: 8.2,
  primary_ext: 'm4a',
  media_type: 'music',
  seeding: false,
  poster: '',
  cover: folderRow.cover,
  watch_id: 7,
  watch_name: 'Late Night',
  source: 'deezer',
  source_id: 'T1',
  duration_ms: 210_000,
  added_at: 1_700_000_000,
};
const secondSong = {
  ...collectedSong,
  title: 'Runaway',
  path: 'Late Night/02 - Runaway.m4a',
  track_number: 2,
  cover: '', // no art of its own: this row must show initials, not Woken's cover
  source_id: 'T2',
  duration_ms: 185_000,
};
const looseSong = {
  ...collectedSong,
  title: 'Unfiled',
  path: 'Unfiled.m4a',
  track_number: 0,
  watch_id: 0,
  watch_name: '',
  source: '',
  source_id: '',
  cover: '',
};

function treePayload(folder = ''): MusicLibraryPayload {
  if (folder === 'Late Night') {
    return {
      folder,
      breadcrumb: [
        { name: 'Music', path: '' },
        { name: 'Late Night', path: 'Late Night' },
      ],
      folders: [],
      songs: [collectedSong, secondSong] as MusicLibraryPayload['songs'],
    };
  }
  return {
    folder: '',
    breadcrumb: [{ name: 'Music', path: '' }],
    folders: [folderRow],
    songs: [looseSong] as MusicLibraryPayload['songs'],
  };
}

let treeOverride: MusicLibraryPayload | null = null;
let deletionResult: MusicDeletionPayload = {
  deleted: true,
  trashed: ['Late Night/01 - Woken.m4a'],
  kept_shared: [],
  left_on_disk: [],
  reason: 'moved to trash',
};

function libraryBody() {
  return {
    movies: [
      {
        name: 'heat.mkv',
        title: 'Heat',
        year: 2025,
        path: '/movies/heat.mkv',
        file_count: 1,
        size_mb: 2_450,
        primary_ext: 'mkv',
        imdb_id: 'tt888',
        seeding: true,
        poster: '',
      },
      {
        // A disk entry without an imdb id has no detail link.
        name: 'disk only special.mkv',
        title: 'Disk Only Special',
        year: null,
        path: '/movies/disk only special.mkv',
        file_count: 2,
        size_mb: 700,
        primary_ext: 'mkv',
        imdb_id: null,
        seeding: false,
        poster: '',
      },
    ],
    shows: [
      {
        name: 'the last of us',
        title: 'The Last of Us',
        year: 2023,
        path: '/tv/the last of us',
        seasons_count: 1,
        episodes_count: 9,
        monitored_count: 9,
        missing: [10, 11],
        monitored: true,
        monitored_id: 5,
        tmdb_id: 1_403,
        seeding: true,
        poster: '',
      },
      {
        name: 'orphan clip',
        title: 'Orphan Clip',
        year: null,
        path: '/tv/orphan clip',
        seasons_count: 0,
        episodes_count: 0,
        monitored_count: 0,
        missing: [],
        monitored: false,
        monitored_id: null,
        tmdb_id: 2_002,
        seeding: false,
        poster: '',
      },
    ],
    music: musicRows,
    sync: {},
    syncing: false,
    storage: { free_bytes: 500_000_000_000, total_bytes: 1_000_000_000_000 },
  };
}

let calls: string[] = [];
let bodies: Record<string, unknown>[] = [];

const stub = (path: string, options?: Record<string, unknown>) => {
  calls.push(path);
  bodies.push(JSON.parse(String(options?.body ?? '{}')) as Record<string, unknown>);
  const [bare] = path.split('?');
  if (bare === '/api/library') return respond(libraryBody());
  if (bare === '/api/library/music') {
    const requested = new URL(path, 'http://localhost').searchParams.get('folder') ?? '';
    return respond(treeOverride ?? treePayload(requested));
  }
  if (bare === '/api/library/music/song/delete' || bare === '/api/library/music/collection/delete') {
    return respond(deletionResult);
  }
  if (bare === '/api/music/preview') return respond({ status: 'ready', url: 'https://cdn.example/clip.mp3' });
  if (bare === '/api/music/track') return respond({ status: 'downloaded', path: collectedSong.path });
  if (bare === '/api/search/movies') {
    return respond([{ id: 'tt999', imdb_id: 'tt999', title: 'Matched Special', year: 2022, poster: '' }]);
  }
  if (bare.startsWith('/api/library/')) return respond({ status: 'ok' });
  if (bare === '/api/queue/import') return respond({ status: 'queued' });
  throw new Error(`unmocked path ${bare}`);
};

// Named so a later test can re-install it: the file's last test restores the
// real fetch, and a test that follows it needs the mock again.
globalThis.fetch = stub;

const rowTitles = (container: HTMLElement): Array<string | null> =>
  Array.from(container.querySelectorAll('[data-testid="library-row"]'))
    .map((row) => row.getAttribute('data-title'));

const findRow = (container: HTMLElement, title: string): HTMLElement =>
  Array.from(container.querySelectorAll('[data-testid="library-row"]'))
    .find((row) => row.getAttribute('data-title') === title) as HTMLElement;

const pill = (container: HTMLElement, label: string): HTMLElement =>
  Array.from(container.querySelectorAll('[data-testid="library-filter-pill"]'))
    .find((button) => button.textContent?.trim() === label) as HTMLElement;

test('filter pills and the sort selector reshape the cached rows', async () => {
  navigate('/library');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  await flush();
  const container = rendered.container;

  // The first visit scans exactly once; the guard ignores cache re-runs.
  for (let attempt = 0; attempt < 3; attempt += 1) await flush();
  expect(calls.filter((path) => path === '/api/library')).toEqual(['/api/library']);
  expect(container.querySelector('[data-testid="library-count"]').textContent).toBe('4 titles');
  expect(container.querySelector('[data-testid="library-seeded"]').textContent).toBe('2 seeded');

  expect(Array.from(container.querySelectorAll('[data-testid="library-filter-pill"]'))
    .map((button) => button.textContent.trim())).toEqual(['All', 'Movies', 'TV Shows', 'Music', 'Seeding']);
  expect(Array.from(container.querySelectorAll('[data-testid="library-sort"] option'))
    .map((option) => option.textContent.trim())).toEqual(['Title', 'Year', 'Size']);
  expect(rowTitles(container)).toEqual(['Disk Only Special', 'Heat', 'Orphan Clip', 'The Last of Us']);

  // Cells and badges still report disk and tracker facts.
  const heat = findRow(container, 'Heat');
  expect(heat.getAttribute('data-kind')).toBe('movie');
  expect(heat.getAttribute('data-seeded')).toBe('true');
  expect(heat.querySelector('[data-testid="library-detail"]').textContent).toBe(
    `1 files · ${formatBytes(2_450 * 1_000_000)}`,
  );
  expect(heat.querySelector('[data-testid="library-badge"]').textContent).toBe(libraryBadgeLabel('available'));
  expect(findRow(container, 'The Last of Us').querySelector('[data-testid="library-badge"]').textContent)
    .toBe(libraryBadgeLabel('monitored'));
  expect(Array.from(container.querySelectorAll('[data-testid="library-link"]'))
    .map((link) => link.getAttribute('href'))).toEqual(['/movie/tt888', '/tv/2002', '/tv/1403']);
  expect(container.querySelectorAll('[data-testid="library-no-action"]').length).toBe(1);

  // Category + state pills filter the same list.
  pill(container, 'Movies').click();
  flushSync();
  expect(container.querySelector('[data-testid="library-tabs"]').getAttribute('data-active')).toBe('movies');
  expect(rowTitles(container)).toEqual(['Disk Only Special', 'Heat']);
  pill(container, 'TV Shows').click();
  flushSync();
  expect(rowTitles(container)).toEqual(['Orphan Clip', 'The Last of Us']);
  pill(container, 'Seeding').click();
  flushSync();
  expect(rowTitles(container)).toEqual(['Heat', 'The Last of Us']);
  pill(container, 'All').click();
  flushSync();
  expect(rowTitles(container).length).toBe(4);

  // Year sorts newest-first; size sorts largest-first; both break ties by title.
  const sort = container.querySelector('[data-testid="library-sort"]') as HTMLSelectElement;
  fireEvent.change(sort, { target: { value: 'year' } });
  flushSync();
  expect(rowTitles(container)).toEqual(['Heat', 'The Last of Us', 'Disk Only Special', 'Orphan Clip']);
  fireEvent.change(sort, { target: { value: 'size' } });
  flushSync();
  expect(rowTitles(container)).toEqual(['Heat', 'Disk Only Special', 'Orphan Clip', 'The Last of Us']);
  fireEvent.change(sort, { target: { value: 'title' } });
  flushSync();
  expect(rowTitles(container)).toEqual(['Disk Only Special', 'Heat', 'Orphan Clip', 'The Last of Us']);
});

test('Rescan Library re-runs the disk scan rather than the queue import', async () => {
  invalidate();
  navigate('/library');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && calls.includes('/api/library'), 24);
  const beforeRescan = calls.filter((path) => path === '/api/library?rescan=true').length;

  rendered.container.querySelector('[data-testid="rescan-library"]').click();
  await settle(() => calls.filter((path) => path === '/api/library?rescan=true').length > beforeRescan, 24);
  await flush();
  expect(calls.filter((path) => path === '/api/library?rescan=true').length).toBe(beforeRescan + 1);
  expect(calls).not.toContain('/api/queue/import');
  expect(rendered.container.querySelector('[data-testid="library-count"]').textContent).toBe('4 titles');
  expect(rendered.container.querySelector('[data-testid="library-storage"]')?.textContent).toContain('free');
});

test('card clicks navigate while action buttons stay isolated and delete is confirmed', async () => {
  navigate('/library');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  await flush();
  const container = rendered.container;

  // The whole card is the detail-route target when the disk row carries an id.
  findRow(container, 'Heat').click();
  flushSync();
  expect(currentPath()).toBe('/movie/tt888');
  navigate('/library');
  flushSync();
  findRow(container, 'The Last of Us').click();
  flushSync();
  expect(currentPath()).toBe('/tv/1403');
  navigate('/library');
  flushSync();

  // Stop seeding posts remove-seed with the on-disk name and never navigates.
  findRow(container, 'Heat').querySelector('[data-testid="stop-seeding"]').click();
  flushSync();
  await settle(() => calls.includes('/api/library/remove-seed'), 24);
  expect(currentPath()).toBe('/library');
  expect(bodies[calls.indexOf('/api/library/remove-seed')]).toEqual({
    kind: 'movie',
    name: 'heat.mkv',
    confirm: false,
  });

  // Track and Untrack both stop propagation; the label reflects stored state.
  const monitored = findRow(container, 'The Last of Us').querySelector('[data-testid="track-toggle"]');
  expect(monitored.textContent).toBe('Untrack');
  monitored.click();
  flushSync();
  await settle(() => calls.includes('/api/library/untrack'), 24);
  expect(currentPath()).toBe('/library');
  expect(bodies[calls.indexOf('/api/library/untrack')]).toEqual({
    kind: 'tv',
    name: 'the last of us',
    confirm: false,
  });

  const unmonitored = findRow(container, 'Orphan Clip').querySelector('[data-testid="track-toggle"]');
  expect(unmonitored.textContent).toBe('Track');
  unmonitored.click();
  flushSync();
  await settle(() => calls.includes('/api/library/track'), 24);
  expect(currentPath()).toBe('/library');
  expect(bodies[calls.indexOf('/api/library/track')]).toEqual({
    kind: 'tv',
    name: 'orphan clip',
    confirm: false,
  });

  // Delete waits for the global confirmation before sending confirm: true.
  const deletes = () => calls.filter((path) => path === '/api/library/delete').length;
  const beforeDelete = deletes();
  findRow(container, 'Heat').querySelector('[data-testid="delete-library"]').click();
  flushSync();
  expect(confirmation()?.kind).toBe('danger');
  expect(confirmation()?.message).toContain('Heat');
  expect(currentPath()).toBe('/library');
  expect(deletes()).toBe(beforeDelete);
  answerConfirmation(true);
  await settle(() => deletes() === beforeDelete + 1, 24);
  expect(bodies[calls.indexOf('/api/library/delete')]).toEqual({
    kind: 'movie',
    name: 'heat.mkv',
    confirm: true,
  });
  expect(currentPath()).toBe('/library');

  findRow(container, 'The Last of Us').querySelector('[data-testid="delete-library"]').click();
  flushSync();
  answerConfirmation(false);
  await flush();
  expect(deletes()).toBe(beforeDelete + 1);
  expect(confirmation()).toBeNull();
  expect(currentPath()).toBe('/library');
});

test('the search box filters the library grid locally without extra backend calls', async () => {
  invalidate();
  navigate('/library?q=heat');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  await flush();
  const container = rendered.container;
  const input = container.querySelector('[data-testid="library-search-input"]') as HTMLInputElement;

  expect(input.value).toBe('heat');
  expect(rowTitles(container)).toEqual(['Heat']);
  expect(findRow(container, 'Heat').querySelector('[data-testid="library-link"]').getAttribute('href')).toBe('/movie/tt888');
  expect(calls.filter((path) => path === '/api/library').length).toBe(1);

  fireEvent.input(input, { target: { value: 'orphan' } });
  flushSync();
  await flush();
  expect(route()?.params?.q).toBe('orphan');
  expect(rowTitles(container)).toEqual(['Orphan Clip']);
  expect(findRow(container, 'Orphan Clip').querySelector('[data-testid="library-link"]').getAttribute('href')).toBe('/tv/2002');

  fireEvent.input(input, { target: { value: '' } });
  flushSync();
  expect(rowTitles(container).length).toBe(4);

  // Unmatched disk entries still match as plain, non-linked cards and support Fix Match.
  navigate('/library?q=special');
  await flush();
  expect(rowTitles(container)).toEqual(['Disk Only Special']);
  expect(findRow(container, 'Disk Only Special').querySelector('[data-testid="library-title-plain"]').textContent).toBe('Disk Only Special');
  expect(findRow(container, 'Disk Only Special').querySelector('[data-testid="library-link"]')).toBeNull();

  // Fix Match modal opens, searches, and posts /api/library/match.
  findRow(container, 'Disk Only Special').querySelector('[data-testid="fix-match"]').click();
  await settle(() => container.querySelector('[data-testid="fix-match-candidate"]') !== null, 24);
  expect(container.querySelector('[data-testid="fix-match-modal"]')).toBeTruthy();
  (container.querySelector('[data-testid="fix-match-candidate"]') as HTMLElement).click();
  await settle(() => calls.includes('/api/library/match'), 24);
  expect(bodies[calls.indexOf('/api/library/match')]).toMatchObject({
    kind: 'movie',
    name: 'disk only special.mkv',
    external_id: 'tt999',
  });

  navigate('/library');
  globalThis.fetch = realFetch;
});

function resetMusicFixtures(): void {
  musicRows = [];
  treeOverride = null;
  deletionResult = {
    deleted: true,
    trashed: ['Late Night/01 - Woken.m4a'],
    kept_shared: [],
    left_on_disk: [],
    reason: 'moved to trash',
  };
  invalidate();
  invalidateMusicTree();
  globalThis.fetch = stub;
}

const musicFolders = (container: HTMLElement): HTMLElement[] =>
  Array.from(container.querySelectorAll('[data-testid="music-folder"]'));
const songRows = (container: HTMLElement): HTMLElement[] =>
  Array.from(container.querySelectorAll('[data-testid="music-song-row"]'));
const songDeletes = (): number => calls.filter((path) => path === '/api/library/music/song/delete').length;
const collectionDeletes = (): number =>
  calls.filter((path) => path === '/api/library/music/collection/delete').length;
const treeReads = (): number => calls.filter((path) => path.startsWith('/api/library/music?')).length;

async function openLateNight(container: HTMLElement): Promise<void> {
  musicFolders(container)[0].click();
  flushSync();
  await settle(() => songRows(container).length === 2, 24);
  await flush();
}

test('the Music filter shows folders instead of a flat tile grid', async () => {
  resetMusicFixtures();
  navigate('/library');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  const container = rendered.container;

  pill(container, 'Music').click();
  flushSync();
  await settle(() => musicFolders(container).length === 1, 24);
  await flush();

  expect(musicFolders(container).map((folder) => folder.getAttribute('data-name'))).toEqual(['Late Night']);
  expect(musicFolders(container)[0].querySelector('[data-testid="music-folder-count"]').textContent).toBe('2 tracks');
  expect(musicFolders(container)[0].querySelector('[data-testid="music-folder-cover"]')?.getAttribute('src'))
    .toBe(folderRow.cover);
  // No music tile cards remain in the Music filter; a loose root song is a row.
  expect(container.querySelectorAll('[data-testid="library-row"][data-kind="music"]').length).toBe(0);
  expect(songRows(container).map((row) => row.getAttribute('data-title'))).toEqual(['Unfiled']);
  expect(songRows(container)[0].querySelector('[data-testid="music-song-cover-fallback"]').textContent).toBe('U');

  globalThis.fetch = realFetch;
});

test('opening a folder shows the ordered playlist row table with per-row art', async () => {
  resetMusicFixtures();
  navigate('/library?kind=music');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;
  await openLateNight(container);

  expect(route()?.params?.folder).toBe('Late Night');
  expect(Array.from(container.querySelectorAll('[data-testid="music-playlist-columns"] th'))
    .slice(0, 5).map((cell) => cell.textContent.trim())).toEqual(['#', 'Title', 'Album', 'Added', 'Time']);
  expect(container.querySelector('[data-testid="music-playlist-name"]').textContent).toBe('Late Night');
  expect(songRows(container).map((row) => row.getAttribute('data-title'))).toEqual(['Woken', 'Runaway']);
  expect(songRows(container)[0].querySelector('[data-testid="music-song-number"]').textContent).toBe('1');
  expect(songRows(container)[0].querySelector('[data-testid="music-song-title"]').textContent).toContain('Aurora');
  expect(songRows(container)[0].querySelector('[data-testid="music-song-album"]').textContent).toBe('Singles');
  expect(songRows(container)[0].querySelector('[data-testid="music-song-added"]').textContent.trim())
    .toBe(new Date(1_700_000_000 * 1000).toLocaleDateString());
  expect(songRows(container)[0].querySelector('[data-testid="music-song-cover"]').getAttribute('src'))
    .toBe(folderRow.cover);
  // A row without a cover gets its own initials, never another song's artwork.
  expect(songRows(container)[1].querySelector('[data-testid="music-song-cover"]')).toBeNull();
  expect(songRows(container)[1].querySelector('[data-testid="music-song-cover-fallback"]').textContent).toBe('R');

  globalThis.fetch = realFetch;
});

test('row deletion confirms first, sends watch_id, and refreshes the tree', async () => {
  resetMusicFixtures();
  clearToasts();
  navigate('/library?kind=music');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;
  await openLateNight(container);

  const before = songDeletes();
  const beforeReads = treeReads();
  songRows(container)[0].querySelector('[data-testid="music-song-delete"]').click();
  flushSync();
  expect(confirmation()?.kind).toBe('danger');
  expect(confirmation()?.message).toContain('Woken');
  expect(songDeletes()).toBe(before);
  answerConfirmation(false);
  await flush();
  expect(songDeletes()).toBe(before);

  songRows(container)[0].querySelector('[data-testid="music-song-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => songDeletes() === before + 1, 24);
  expect(bodies[calls.indexOf('/api/library/music/song/delete')]).toEqual({
    path: 'Late Night/01 - Woken.m4a',
    watch_id: 7,
    confirm: true,
  });
  await settle(() => treeReads() > beforeReads, 24);
  expect(toasts().at(-1)?.kind).toBe('success');

  globalThis.fetch = realFetch;
});

test('a shared-file deletion shows a kept-shared notice rather than claiming removal', async () => {
  resetMusicFixtures();
  clearToasts();
  deletionResult = {
    // The backend reports a kept shared file as a completed deletion of the
    // membership; only a real refusal sets deleted: false.
    deleted: true,
    trashed: [],
    kept_shared: ['Late Night/01 - Woken.m4a'],
    left_on_disk: [],
    reason: 'kept: another collection still lists this file',
  };
  navigate('/library?kind=music');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;
  await openLateNight(container);

  songRows(container)[0].querySelector('[data-testid="music-song-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => container.querySelector('[data-testid="music-deletion-notice"]') !== null, 24);
  const notice = container.querySelector('[data-testid="music-deletion-notice"]').textContent;
  expect(notice).toContain('Kept in another collection');
  expect(notice).toContain('Late Night/01 - Woken.m4a');
  expect(notice).not.toContain('Moved to trash');
  expect(container.querySelector('[data-testid="music-deletion-notice"]').getAttribute('data-tone'))
    .toBe('info');
  expect(toasts().at(-1)?.kind).toBe('info');

  globalThis.fetch = realFetch;
});

test('a refused deletion is shown as a failure, not a green success', async () => {
  resetMusicFixtures();
  clearToasts();
  deletionResult = {
    deleted: false,
    trashed: [],
    kept_shared: [],
    left_on_disk: [],
    reason: 'a collection owns this file: resend with its watch_id',
  };
  navigate('/library?kind=music');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;
  await openLateNight(container);

  songRows(container)[0].querySelector('[data-testid="music-song-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => container.querySelector('[data-testid="music-deletion-notice"]') !== null, 24);
  const notice = container.querySelector('[data-testid="music-deletion-notice"]');
  expect(notice.textContent).toContain('resend with its watch_id');
  expect(notice.getAttribute('data-tone')).toBe('error');
  expect(notice.className).toContain('rose');
  expect(toasts().at(-1)?.kind).toBe('error');
  expect(toasts().at(-1)?.message).toContain('resend with its watch_id');

  globalThis.fetch = realFetch;
});

test('collection deletion confirms with watch_id and returns to the folder root', async () => {
  resetMusicFixtures();
  deletionResult = {
    deleted: true,
    trashed: ['Late Night/01 - Woken.m4a', 'Late Night/02 - Runaway.m4a'],
    kept_shared: [],
    left_on_disk: [],
    reason: 'collection removed: monitoring stopped',
  };
  navigate('/library?kind=music&folder=Late%20Night');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => songRows(rendered.container).length === 2, 24);
  const container = rendered.container;

  const before = collectionDeletes();
  container.querySelector('[data-testid="music-collection-delete"]').click();
  flushSync();
  expect(confirmation()?.message).toContain('Late Night');
  answerConfirmation(false);
  await flush();
  expect(collectionDeletes()).toBe(before);

  container.querySelector('[data-testid="music-collection-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => collectionDeletes() === before + 1, 24);
  expect(bodies[calls.indexOf('/api/library/music/collection/delete')]).toEqual({
    watch_id: 7,
    confirm: true,
  });
  await settle(() => route()?.params?.folder === undefined, 24);
  expect(container.querySelector('[data-testid="music-deletion-notice"]').textContent).toContain('Moved to trash');

  globalThis.fetch = realFetch;
});

test('a loose root song is deleted path-only without a watch_id', async () => {
  resetMusicFixtures();
  navigate('/library?kind=music');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => songRows(rendered.container).length === 1, 24);
  const container = rendered.container;

  songRows(container)[0].querySelector('[data-testid="music-song-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => songDeletes() === 1, 24);
  expect(bodies[calls.indexOf('/api/library/music/song/delete')]).toEqual({
    path: 'Unfiled.m4a',
    confirm: true,
  });

  globalThis.fetch = realFetch;
});

test('owned rows play from the local stream endpoint with no download button', async () => {
  resetMusicFixtures();
  navigate('/library?kind=music&folder=Late%20Night');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => songRows(rendered.container).length === 2, 24);
  const container = rendered.container;

  // An owned file is already on disk: no re-download button and no YouTube
  // preview action to fetch one.
  expect(container.querySelector('[data-testid="music-song-preview"]')).toBeNull();
  expect(container.querySelector('[data-testid="music-song-download"]')).toBeNull();

  const play = songRows(container)[0].querySelector('[data-testid="music-song-play"]');
  play.click();
  flushSync();
  const audio = container.querySelector('[data-testid="music-song-audio"]') as HTMLAudioElement | null;
  expect(audio).toBeTruthy();
  expect(audio?.getAttribute('src')).toBe(
    `/api/library/music/stream?path=${encodeURIComponent('Late Night/01 - Woken.m4a')}`,
  );
  expect(play?.getAttribute('aria-pressed')).toBe('true');
  // Playing a local file never contacts the music preview or download path.
  expect(calls.some((path) => path.startsWith('/api/music/'))).toBe(false);

  play.click();
  flushSync();
  expect(container.querySelector('[data-testid="music-song-audio"]')).toBeNull();
  expect(play?.getAttribute('aria-pressed')).toBe('false');

  globalThis.fetch = realFetch;
});

test('the Music pill syncs ?kind=music into the address and All clears it', async () => {
  resetMusicFixtures();
  navigate('/library');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  await flush();
  const container = rendered.container;

  // The Music filter writes its state into the address, so a reload or
  // Back/Forward keeps the view instead of dropping back to All.
  pill(container, 'Music').click();
  flushSync();
  expect(route()?.view).toBe('library');
  expect(route()?.params?.kind).toBe('music');

  pill(container, 'All').click();
  flushSync();
  expect(route()?.view).toBe('library');
  expect(route()?.params?.kind).toBeUndefined();

  globalThis.fetch = realFetch;
});

test('downloaded songs stay out of the All poster grid', async () => {
  resetMusicFixtures();
  // The library payload carries the track row; All must still show only
  // movies and shows, with music behind the Music filter's folder view.
  musicRows = [{ ...collectedSong }];
  navigate('/library');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  await flush();
  const container = rendered.container;

  expect(container.querySelectorAll('[data-testid="library-row"][data-kind="music"]')).toHaveLength(0);
  expect(rowTitles(container)).not.toContain('Woken');
  expect(rowTitles(container)).toContain('Heat');

  // The same track is still reachable through the Music filter.
  pill(container, 'Music').click();
  flushSync();
  await settle(() => musicFolders(container).length === 1, 24);
  expect(musicFolders(container)[0].getAttribute('data-name')).toBe('Late Night');

  globalThis.fetch = realFetch;
});

test('a saved folder deep link opens the row list and the plain address releases it', async () => {
  resetMusicFixtures();
  navigate('/library?kind=music&folder=Late%20Night');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => songRows(rendered.container).length === 2, 24);
  const container = rendered.container;

  expect(container.querySelector('[data-testid="library-tabs"]').getAttribute('data-active')).toBe('music');
  expect(container.querySelector('[data-testid="music-playlist-name"]').textContent).toBe('Late Night');

  navigate('/library');
  await settle(() => rowTitles(container).length === 4, 24);
  expect(container.querySelector('[data-testid="library-tabs"]').getAttribute('data-active')).toBe('all');
  expect(container.querySelector('[data-testid="music-folder"]')).toBeNull();

  // A pill click on the plain address still lands, because the address did
  // not change and so has nothing to re-apply over it.
  pill(container, 'Music').click();
  flushSync();
  await settle(() => musicFolders(container).length === 1, 24);
  expect(musicFolders(container).map((folder) => folder.getAttribute('data-name'))).toEqual(['Late Night']);

  globalThis.fetch = realFetch;
});

test('collection deletion uses the folder watch id, not a song from another watch', async () => {
  resetMusicFixtures();
  treeOverride = {
    folder: 'Late Night',
    breadcrumb: [
      { name: 'Music', path: '' },
      { name: 'Late Night', path: 'Late Night' },
    ],
    folders: [{ ...folderRow, watch_id: 42 }],
    songs: [
      { ...collectedSong, watch_id: 9 },
      { ...secondSong, watch_id: 9 },
    ] as MusicLibraryPayload['songs'],
  };
  navigate('/library?kind=music&folder=Late%20Night');
  calls = [];
  bodies = [];
  const rendered = render(LibraryPage);
  await settle(() => songRows(rendered.container).length === 2, 24);
  const container = rendered.container;

  container.querySelector('[data-testid="music-collection-delete"]').click();
  flushSync();
  answerConfirmation(true);
  await settle(() => calls.includes('/api/library/music/collection/delete'), 24);
  expect(bodies[calls.indexOf('/api/library/music/collection/delete')]).toEqual({
    watch_id: 42,
    confirm: true,
  });

  globalThis.fetch = realFetch;
});

test('a stale folder cover falls back to that folder’s initials', async () => {
  resetMusicFixtures();
  treeOverride = {
    ...treePayload(),
    folders: [{ ...folderRow, cover: 'https://stale.example/missing.jpg' }],
  };
  navigate('/library?kind=music');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;

  expect(musicFolders(container)[0].querySelector('[data-testid="music-folder-cover"]')).toBeTruthy();
  await fireEvent.error(musicFolders(container)[0].querySelector('[data-testid="music-folder-cover"]'));
  flushSync();
  expect(musicFolders(container)[0].querySelector('[data-testid="music-folder-cover"]')).toBeNull();
  expect(musicFolders(container)[0].querySelector('[data-testid="music-folder-cover-fallback"]').textContent).toBe('LN');

  globalThis.fetch = realFetch;
});

test('the search box filters the Music tree and keeps its router state', async () => {
  resetMusicFixtures();
  navigate('/library?kind=music');
  calls = [];
  const rendered = render(LibraryPage);
  await settle(() => musicFolders(rendered.container).length === 1, 24);
  const container = rendered.container;
  const input = container.querySelector('[data-testid="library-search-input"]') as HTMLInputElement;

  fireEvent.input(input, { target: { value: 'late' } });
  flushSync();
  await flush();
  expect(route()?.params?.q).toBe('late');
  expect(route()?.params?.kind).toBe('music');
  expect(musicFolders(container).map((folder) => folder.getAttribute('data-name'))).toEqual(['Late Night']);
  expect(songRows(container)).toEqual([]);

  fireEvent.input(input, { target: { value: 'aurora' } });
  flushSync();
  await flush();
  expect(musicFolders(container)).toEqual([]);
  expect(songRows(container).map((row) => row.getAttribute('data-title'))).toEqual(['Unfiled']);

  fireEvent.input(input, { target: { value: '' } });
  flushSync();
  await flush();
  expect(musicFolders(container).length).toBe(1);
  expect(songRows(container).map((row) => row.getAttribute('data-title'))).toEqual(['Unfiled']);

  globalThis.fetch = realFetch;
});
