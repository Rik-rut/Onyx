import { flushSync } from 'svelte';
import { expect, test } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import LibraryPage from '../src/components/LibraryPage.svelte';
import { currentPath, navigate, route } from '../src/lib/router.svelte';
import { formatBytes, libraryBadgeLabel } from '../src/lib/api';
import { answerConfirmation, confirmation } from '../src/lib/stores/ui.svelte';
import { invalidate, isCached, libraryCount, seededTitles } from '../src/lib/stores/library.svelte';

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

test('downloaded music is filtered and searched like any other library content', async () => {
  musicRows = [
    {
      name: 'Aurora - Singles',
      title: 'Woken',
      artist: 'Aurora',
      album: 'Singles',
      track_number: 3,
      year: null,
      path: 'Aurora/Singles/03 - Woken.m4a',
      file_count: 1,
      size_mb: 1_200,
      primary_ext: 'm4a',
      media_type: 'music',
      seeding: false,
      poster: '',
      cover: 'https://i.scdn.co/hits.jpg',
      watch_id: 7,
      watch_name: 'Today’s Top Hits',
      source: 'spotify',
      source_id: 'TRK3',
      duration_ms: 210_000,
    },
  ];
  invalidate();
  globalThis.fetch = stub;
  navigate('/library');
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  const container = rendered.container;

  // The Music filter is a category like Movies or TV Shows, and the row
  // carries the identity a person scans for: who performed it, which album
  // it sat on, and the position it held in the list it came from.
  pill(container, 'Music').click();
  flushSync();
  expect(rowTitles(container)).toEqual(['Woken']);
  const track = findRow(container, 'Woken');
  expect(track.getAttribute('data-kind')).toBe('music');
  expect(track.querySelector('[data-testid="library-detail"]')?.textContent).toBe(
    `Aurora · Singles · #3 in Today’s Top Hits · ${formatBytes(1_200 * 1_000_000)}`,
  );
  // The artwork is the watch's own, and the card points at the watch page
  // because that is where a track's actions live: a track has no seeding,
  // no tracking and no daemon to remove, so it gets no movie/tv action strip.
  expect(track.querySelector('[data-testid="library-link"]')?.getAttribute('href')).toBe('/playlists');
  expect(track.querySelectorAll('[data-testid="fix-match"]').length).toBe(0);
  expect(track.querySelectorAll('[data-testid="delete-library"]').length).toBe(0);
  expect(container.querySelector('[data-testid="library-music-count"]')?.textContent).toBe('1 tracks');

  // The box matches artist, album and the playlist a track came from, not
  // just a title: that is how a person names something they already own.
  pill(container, 'All').click();
  navigate('/library?q=aurora');
  await settle(() => rowTitles(container).includes('Woken'), 24);
  expect(rowTitles(container)).toEqual(['Woken']);
  navigate('/library?q=today');
  await settle(() => rowTitles(container).includes('Woken'), 24);
  expect(rowTitles(container)).toEqual(['Woken']);
  navigate('/library');
  musicRows = [];
  globalThis.fetch = realFetch;
});

test('a track no watch filed is listed from the folder layout and stays plain', async () => {
  // A one-shot download ("Download all", a single track) created no watch, so
  // the row carries no watch identity: the layout it was filed into is all the
  // Library knows, and there is no watch page for the card to point at.
  musicRows = [
    {
      name: 'Aurora - Singles',
      title: 'Woken',
      artist: 'Aurora',
      album: 'Singles',
      track_number: 1,
      year: null,
      path: 'Aurora/Singles/01 - Woken.m4a',
      file_count: 1,
      size_mb: 1_200,
      primary_ext: 'm4a',
      media_type: 'music',
      seeding: false,
      poster: '',
      cover: '',
      watch_id: 0,
      watch_name: '',
      source: '',
      source_id: '',
      duration_ms: 0,
    },
  ];
  invalidate();
  globalThis.fetch = stub;
  navigate('/library');
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  const container = rendered.container;

  pill(container, 'Music').click();
  flushSync();
  expect(rowTitles(container)).toEqual(['Woken']);
  const track = findRow(container, 'Woken');
  expect(track.getAttribute('data-kind')).toBe('music');
  // The position comes from the file layout, and there is no playlist to
  // name: "in …" would be a guess the layout never carried.
  expect(track.querySelector('[data-testid="library-detail"]')?.textContent).toBe(
    `Aurora · Singles · #1 · ${formatBytes(1_200 * 1_000_000)}`,
  );
  // No watch page exists for a one-shot download, so the card is plain rather
  // than a dead link, and it keeps its initials artwork fallback.
  expect(track.querySelector('[data-testid="library-link"]')).toBeNull();
  expect(track.querySelector('[data-testid="library-title-plain"]')?.textContent).toBe('Woken');
  expect(track.querySelectorAll('[data-testid="fix-match"]').length).toBe(0);
  expect(track.querySelectorAll('[data-testid="delete-library"]').length).toBe(0);
  expect(container.querySelector('[data-testid="library-music-count"]')?.textContent).toBe('1 tracks');

  musicRows = [];
  globalThis.fetch = realFetch;
});

test('the My Media Music address opens the view already showing the collection', async () => {
  musicRows = [
    {
      name: 'Aurora - Singles',
      title: 'Woken',
      artist: 'Aurora',
      album: 'Singles',
      track_number: 3,
      year: null,
      path: 'Aurora/Singles/03 - Woken.m4a',
      file_count: 1,
      size_mb: 1_200,
      primary_ext: 'm4a',
      media_type: 'music',
      seeding: false,
      poster: '',
      cover: 'https://i.scdn.co/hits.jpg',
      watch_id: 7,
      watch_name: 'Today’s Top Hits',
      source: 'spotify',
      source_id: 'TRK3',
      duration_ms: 210_000,
    },
  ];
  invalidate();
  globalThis.fetch = stub;

  // The nav's My Media Music entry arrives as `/library?kind=music`, so the
  // filter has to be chosen by the address: someone who clicked a Music
  // link should not have to hunt for a pill to get what the link promised.
  navigate('/library?kind=music');
  const rendered = render(LibraryPage);
  await settle(() => isCached() && libraryCount() === 4, 24);
  const container = rendered.container;
  expect(container.querySelector('[data-testid="library-tabs"]')?.getAttribute('data-active')).toBe('music');
  expect(rowTitles(container)).toEqual(['Woken']);

  // Arriving at the plain address releases the collection again: the Library
  // view shows the Library, rather than a filter someone left open earlier.
  navigate('/library');
  await settle(() => rowTitles(container).length === 5, 24);
  expect(container.querySelector('[data-testid="library-tabs"]')?.getAttribute('data-active')).toBe('all');
  expect(rowTitles(container)).toContain('Woken');

  // A pill click on the plain address still lands, because the address did
  // not change and so has nothing to re-apply over it.
  pill(container, 'Music').click();
  flushSync();
  expect(rowTitles(container)).toEqual(['Woken']);

  musicRows = [];
  globalThis.fetch = realFetch;
});
