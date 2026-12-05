import { expect, test } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { clearToasts, toasts } from '../src/lib/stores/ui.svelte';
import SearchPage from '../src/components/SearchPage.svelte';
import { route, setLocation } from '../src/lib/router.svelte';
import {
  errors,
  lastAttempt,
  movies,
  music,
  opened as openedPlaylist,
  perform,
  retry,
  retryMovies,
  retryMusic,
  retryTv,
  tv,
} from '../src/lib/stores/search.svelte';
import { findShow, invalidate, refresh } from '../src/lib/stores/library.svelte';
import { recentSearches } from '../src/lib/stores/ui.svelte';

declare const globalThis: {
  fetch: (path: string, options?: { body?: string }) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

const movieResults = [
  { title: 'Dune Part Two', year: 2024, imdb_id: 'tt111', poster: '', rating: 8.2 },
  { title: 'Dune', year: 1984, imdb_id: 'tt444', poster: '', rating: 5.9 },
];
const tvResults = [{ title: 'Dune: Prophecy', tmdb_id: 4455, poster: '', rating: 7.1 }];
// A song named after the film: the Music tab is the only place it may appear.
const musicPayload = {
  mode: 'search',
  tracks: [
    {
      source: 'deezer',
      source_id: 'TRK1',
      artist: 'Duney Soh',
      title: 'Dune',
      album: 'Singles',
      track_number: 1,
      duration_ms: 210_000,
      cover: 'https://cd.al/dune.jpg',
      album_id: 'ALB1',
      order: 1,
      media_type: 'music',
    },
  ],
  albums: [],
  playlists: [],
  errors: {},
};
const libraryPayload = {
  movies: [
    {
      name: 'Dune.Part.Two.2024',
      title: 'Dune Part Two',
      year: 2024,
      path: '/library/movies/dune',
      file_count: 1,
      size_mb: 2200,
      primary_ext: 'mkv',
      imdb_id: 'tt111',
      seeding: true,
      poster: '',
    },
  ],
  shows: [
    {
      name: 'Dune.Prophecy',
      title: 'Dune: Prophecy',
      year: 2024,
      path: '/library/tv/dune-prophecy',
      seasons_count: 1,
      episodes_count: 5,
      monitored_count: 5,
      missing: [],
      monitored: true,
      monitored_id: 12,
      tmdb_id: 4455,
      seeding: false,
      poster: '',
    },
  ],
  sync: {},
};

let tvDown = false;
let musicDown = false;

// The music tab's action endpoints, exercised by the download/watch tests.
let trackBodies: Array<Record<string, unknown>> = [];
let trackResult: Record<string, unknown> = { status: 'downloaded', path: 'music/x.m4a' };
let downloadBodies: Array<Record<string, unknown>> = [];
let albumDownloadResult: Record<string, unknown> = {
  status: 'done', playlist: { name: 'Dune Soundtrack' }, downloaded: 2, failed: 0, results: [],
};
let holdAlbumDownload = false;
let releaseAlbumDownload: ((body: unknown) => void) | null = null;
let playlistPosts: Array<Record<string, unknown>> = [];
let playlistPostConflict = false;
let musicResponseOverride: Record<string, unknown> | null = null;

function serve(calls: string[]): void {
  trackBodies = [];
  trackResult = { status: 'downloaded', path: 'music/x.m4a' };
  downloadBodies = [];
  albumDownloadResult = {
    status: 'done', playlist: { name: 'Dune Soundtrack' }, downloaded: 2, failed: 0, results: [],
  };
  holdAlbumDownload = false;
  releaseAlbumDownload = null;
  playlistPosts = [];
  playlistPostConflict = false;
  musicResponseOverride = null;
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    const parts = path.split('?');
    const bare = parts[0];
    const queryPart = parts.length > 1 ? parts[1] : '';
    const method = String(options?.method ?? 'GET').toUpperCase();
    calls.push(path);
    const respond = (body: unknown) => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(body),
    });
    if (bare === '/api/search/tv' && tvDown) {
      return {
        ok: false,
        status: 502,
        statusText: 'Bad Gateway',
        text: async () => JSON.stringify({ detail: 'tv indexer timed out' }),
      };
    }
    if (bare === '/api/search/music' && musicDown) {
      return {
        ok: false,
        status: 500,
        statusText: 'Internal Server Error',
        text: async () => JSON.stringify({ detail: 'Music search unavailable: all sources offline' }),
      };
    }
    if (bare === '/api/search/movies') return respond(queryPart.includes('zzzz') ? [] : movieResults);
    if (bare === '/api/search/tv') return respond(queryPart.includes('zzzz') ? [] : tvResults);
    if (bare === '/api/search/music') {
      if (musicResponseOverride) return respond(musicResponseOverride);
      const empty = { mode: 'search', tracks: [], albums: [], playlists: [], errors: {} };
      return respond(queryPart.includes('zzzz') ? empty : musicPayload);
    }
    if (bare === '/api/music/track') {
      trackBodies.push(JSON.parse(String(options?.body ?? '{}')) as Record<string, unknown>);
      return respond(trackResult);
    }
    if (bare === '/api/music/playlist/download') {
      downloadBodies.push(JSON.parse(String(options?.body ?? '{}')) as Record<string, unknown>);
      if (holdAlbumDownload) {
        return new Promise((resolve) => {
          releaseAlbumDownload = (body: unknown) => resolve(respond(body));
        }) as never;
      }
      return respond(albumDownloadResult);
    }
    if (bare === '/api/playlists') {
      if (method === 'POST') {
        playlistPosts.push(JSON.parse(String(options?.body ?? '{}')) as Record<string, unknown>);
        if (playlistPostConflict) {
          return {
            ok: false,
            status: 409,
            statusText: 'Conflict',
            text: async () => JSON.stringify({ detail: 'already watched: Dune Soundtrack' }),
          };
        }
        return respond({
          status: 'watching',
          watch: {
            id: 3, source: 'deezer', kind: 'playlist', ref: 'P9', url: 'https://www.deezer.com/playlist/P9',
            name: 'Watched List', interval_minutes: 60, enabled: 1, last_checked_at: null,
            track_count: 2, done: 0, failed: 0, pending: 2, playlist_file: '',
          },
        });
      }
      return respond([]);
    }
    if (bare === '/api/library') return respond(libraryPayload);
    throw new Error(`unmocked ${bare}`);
  };
}

const searchCalls = (calls: string[]) => calls.filter((path) => path.startsWith('/api/search/'));

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries = 60): Promise<void> => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    if (done()) return;
    await flush();
  }
};
const settleText = async (container: HTMLElement, selector: string, expected: string): Promise<void> => {
  await settle(() => {
    const node = container.querySelector(selector);
    return Boolean(node) && (node?.textContent ?? '').includes(expected);
  });
};

test('parallel sources fill tabs, badges, and availability pills', async () => {
  const calls: string[] = [];
  tvDown = false;
  serve(calls);
  invalidate();
  await refresh();
  setLocation('/search', 'q=dune');
  const rendered = render(SearchPage);
  expect(route()?.view).toBe('search');
  expect(route()?.params.q).toBe('dune');
  // All three sources issued before any response resolved: parallel, one each.
  // The store's parallel trio, then the Music tab's own raw-payload read.
  expect(searchCalls(calls)).toEqual([
    '/api/search/movies?q=dune',
    '/api/search/tv?q=dune',
    '/api/search/music?q=dune&limit=20',
    '/api/search/music?q=dune&limit=20',
  ]);
  await lastAttempt();
  await flush();

  expect(movies()).toHaveLength(2);
  expect(tv()).toHaveLength(1);
  expect(music()).toHaveLength(1);
  expect(errors()).toEqual({ movies: null, tv: null, music: null });
  expect(recentSearches()).toContain('dune');

  expect(rendered.container.querySelector('[data-testid="badge-movies"]').getAttribute('data-count')).toBe(
    '2',
  );
  expect(rendered.container.querySelector('[data-testid="badge-tv"]').getAttribute('data-count')).toBe('1');
  expect(rendered.container.querySelector('[data-testid="badge-music"]').getAttribute('data-count')).toBe('1');

  const cards = rendered.container.querySelectorAll('[data-testid="poster-card"]');
  expect(cards.length).toBe(3);
  expect(Array.from(cards).map((card) => card.getAttribute('data-kind'))).toEqual(['movie', 'movie', 'tv']);

  // Availability pills render only for ids the disk library actually seeds.
  const pills = rendered.container.querySelectorAll('[data-testid="availability-pill"]');
  expect(Array.from(pills).map((pill) => pill.getAttribute('data-id'))).toEqual(['tt111', '4455']);
  expect(findShow(4455)).toBeTruthy();

  // Typing isolation: the song named "Dune" is a Music row, and neither the
  // Movies nor the TV Shows section contains it.
  const musicSection = rendered.container.querySelector('[data-testid="rows-music"]');
  expect(musicSection).toBeTruthy();
  expect(musicSection?.textContent ?? '').toContain('Duney Soh');
  expect(rendered.container.querySelectorAll('[data-testid="search-row"][data-kind="music"]').length).toBe(1);
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"][data-kind="music"]').length).toBe(0);

  // Tab buttons filter rows while the per-type badges stay put.
  rendered.container.querySelector('[data-testid="tab-movies"]').click();
  await flush();
  expect(rendered.container.querySelector('[data-testid="rows-tv"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="rows-music"]')).toBeNull();
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"]').length).toBe(2);

  rendered.container.querySelector('[data-testid="tab-tv"]').click();
  await flush();
  expect(rendered.container.querySelector('[data-testid="rows-movies"]')).toBeNull();
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"]').length).toBe(1);

  rendered.container.querySelector('[data-testid="tab-music"]').click();
  await flush();
  expect(rendered.container.querySelector('[data-testid="rows-movies"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="rows-tv"]')).toBeNull();
  expect(rendered.container.querySelectorAll('[data-testid="search-row"][data-kind="music"]').length).toBe(1);

  rendered.container.querySelector('[data-testid="tab-all"]').click();
  await flush();
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"]').length).toBe(3);
  expect(rendered.container.querySelectorAll('[data-testid="search-row"][data-kind="music"]').length).toBe(1);
  globalThis.fetch = realFetch;
});

test('a dead tv indexer degrades to a retry panel; retry re-requests only tv', async () => {
  const calls: string[] = [];
  tvDown = true;
  serve(calls);
  invalidate();
  await refresh();
  // Distinct query: the store dedupes a re-perform of the same attempted one.
  setLocation('/search', 'q=heat');
  const rendered = render(SearchPage);
  expect(searchCalls(calls)).toEqual([
    '/api/search/movies?q=heat',
    '/api/search/tv?q=heat',
    '/api/search/music?q=heat&limit=20',
    '/api/search/music?q=heat&limit=20',
  ]);
  await lastAttempt();
  await flush();

  expect(errors()).toEqual({ movies: null, tv: 'tv indexer timed out (HTTP 502)', music: null });
  expect(movies()).toHaveLength(2);
  expect(tv()).toEqual([]);

  expect(rendered.container.querySelector('[data-testid="error-tv"]')).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="error-tv-message"]').textContent).toContain(
    'tv indexer timed out',
  );
  expect(rendered.container.querySelector('[data-testid="error-movies"]')).toBeNull();
  // The surviving source still renders its rows next to the panel.
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"][data-kind="movie"]').length).toBe(
    2,
  );
  // Only the failed source gets a retry affordance.
  expect(rendered.container.querySelector('[data-testid="retry-tv"]')).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="retry-movies"]')).toBeNull();

  tvDown = false;
  const beforeRetry = calls.length;
  rendered.container.querySelector('[data-testid="retry-tv"]').click();
  expect(searchCalls(calls.slice(beforeRetry))).toEqual(['/api/search/tv?q=heat']);
  await lastAttempt();
  await flush();
  expect(errors().tv).toBeNull();
  expect(tv()).toHaveLength(1);
  expect(rendered.container.querySelectorAll('[data-testid="poster-card"]').length).toBe(3);
  globalThis.fetch = realFetch;
});

test('retry() re-requests only failed sources', async () => {
  const calls: string[] = [];
  tvDown = true;
  serve(calls);
  setLocation('/search', 'q=dune');
  const rendered = render(SearchPage);
  await lastAttempt();
  await flush();
  expect(errors().tv).toContain('tv indexer timed out');

  tvDown = false;
  const beforeRetry = calls.length;
  await retry();
  expect(searchCalls(calls.slice(beforeRetry))).toEqual(['/api/search/tv?q=dune']);
  await flush();
  expect(errors()).toEqual({ movies: null, tv: null, music: null });
  expect(tv()).toHaveLength(1);
  globalThis.fetch = realFetch;
});

test('a query nothing matches renders the No results panel', async () => {
  const calls: string[] = [];
  tvDown = false;
  serve(calls);
  setLocation('/search', 'q=zzzz');
  const rendered = render(SearchPage);
  expect(searchCalls(calls)).toEqual([
    '/api/search/movies?q=zzzz',
    '/api/search/tv?q=zzzz',
    '/api/search/music?q=zzzz&limit=20',
    '/api/search/music?q=zzzz&limit=20',
  ]);
  await lastAttempt();
  await flush();

  expect(movies()).toEqual([]);
  expect(tv()).toEqual([]);
  expect(music()).toEqual([]);
  expect(errors()).toEqual({ movies: null, tv: null, music: null });
  expect(rendered.container.querySelector('[data-testid="poster-card"]')).toBeNull();
  const empty = rendered.container.querySelector('[data-testid="search-empty"]');
  expect(empty).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="search-empty-message"]').textContent).toContain(
    'zzzz',
  );
  globalThis.fetch = realFetch;
});


test('a dead music source retries alone while movies and tv stay visible', async () => {
  const calls: string[] = [];
  tvDown = false;
  musicDown = true;
  serve(calls);
  setLocation('/search', 'q=opera');
  const rendered = render(SearchPage);
  expect(searchCalls(calls)).toEqual([
    '/api/search/movies?q=opera',
    '/api/search/tv?q=opera',
    '/api/search/music?q=opera&limit=20',
    '/api/search/music?q=opera&limit=20',
  ]);
  await lastAttempt();
  await flush();

  // The failed tab shows its own retry panel; the other two keep their rows.
  expect(errors().music).toContain('Music search unavailable');
  expect(music()).toEqual([]);
  expect(movies()).toHaveLength(2);
  expect(tv()).toHaveLength(1);
  expect(rendered.container.querySelector('[data-testid="error-music"]')).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="error-movies"]')).toBeNull();
  expect(
    rendered.container.querySelectorAll('[data-testid="poster-card"][data-kind="movie"]').length,
  ).toBe(2);

  musicDown = false;
  const beforeRetry = calls.length;
  rendered.container.querySelector('[data-testid="retry-music"]').click();
  // The retry re-requests the store's music source and then re-reads the
  // tab's own raw payload, so a recovered source fills both at once. The
  // second read starts only after the store attempt resolves, so wait for
  // both calls to land before asserting.
  await settle(() => searchCalls(calls.slice(beforeRetry)).length >= 2);
  expect(searchCalls(calls.slice(beforeRetry))).toEqual([
    '/api/search/music?q=opera&limit=20',
    '/api/search/music?q=opera&limit=20',
  ]);
  await lastAttempt();
  await flush();
  expect(errors().music).toBeNull();
  expect(music()).toHaveLength(1);
  expect(rendered.container.querySelector('[data-testid="rows-music"]')).toBeTruthy();
  await settleText(rendered.container, '[data-testid="music-title"]', 'Dune');
  globalThis.fetch = realFetch;
});

test('a pasted link in music search opens that playlist', async () => {
  const calls: string[] = [];
  tvDown = false;
  musicDown = false;
  const link = 'https://open.spotify.com/playlist/XYZ';
  globalThis.fetch = (path: string) => {
    const parts = path.split('?');
    const bare = parts[0];
    const queryPart = parts.length > 1 ? parts[1] : '';
    calls.push(path);
    const respond = (body: unknown) => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(body),
    });
    if (bare === '/api/search/music') {
      // The backend opens the link rather than searching its text, and says
      // which list it opened so the tab is not a pile of unlabeled rows.
      return respond({
        ...musicPayload,
        mode: 'link',
        playlist: {
          source: 'spotify',
          playlist_id: 'XYZ',
          name: 'Today’s Top Hits',
          kind: 'playlist',
          url: link,
          cover: '',
          tracks: musicPayload.tracks,
          complete: true,
        },
      });
    }
    if (bare === '/api/search/movies' || bare === '/api/search/tv') return respond([]);
    if (bare === '/api/library') return respond(libraryPayload);
    throw new Error(`unmocked ${bare}`);
  };
  setLocation('/search', `q=${encodeURIComponent(link)}`);
  const rendered = render(SearchPage);
  await lastAttempt();
  await flush();

  expect(calls.some((path) => path.startsWith('/api/search/music?q='))).toBe(true);
  expect(music().map((row) => row.title)).toEqual(['Dune']);
  expect(rendered.container.querySelector('[data-testid="rows-music"]')).toBeTruthy();
  // The label is the difference between "the link worked" and "nothing happened
  // to my paste", which is how the bug was reported.
  expect(openedPlaylist()?.name).toBe('Today’s Top Hits');
  const openedLine = rendered.container.querySelector('[data-testid="music-opened"]');
  expect(openedLine?.textContent?.replace(/\s+/g, ' ').trim()).toContain('Today’s Top Hits');
  globalThis.fetch = realFetch;
});

test('a TV-only title stays out of Movies and in TV Shows', async () => {
  // User story: "naruto" is a TV series on IMDb. The backend now drops
  // TV-typed entries from /api/search/movies, so only the TV section keeps it.
  const calls: string[] = [];
  const narutoTv = [
    { title: 'Naruto', year: 2002, tmdb_id: 495, imdb_id: 'tt0409591', poster: '', rating: 8.7 },
  ];

  globalThis.fetch = (path: string) => {
    const parts = path.split('?');
    const bare = parts[0];
    const queryPart = parts.length > 1 ? parts[1] : '';
    calls.push(path);
    const respond = (body: unknown) => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(body),
    });
    if (bare === '/api/search/movies') return respond(queryPart.includes('naruto') ? [] : movieResults);
    if (bare === '/api/search/tv') return respond(queryPart.includes('naruto') ? narutoTv : []);
    if (bare === '/api/search/music') {
      // A "Naruto" song exists, and it belongs only to the Music tab.
      return respond({
        mode: 'search',
        tracks: [
          {
            source: 'deezer',
            source_id: 'TRKN',
            artist: 'Naruto Cast',
            title: 'Naruto Main Theme',
            album: 'Anime OST',
            duration_ms: 95_000,
            cover: '',
            order: 1,
            media_type: 'music',
          },
        ],
        albums: [],
        playlists: [],
        errors: {},
      });
    }
    if (bare === '/api/library') return respond(libraryPayload);
    throw new Error(`unmocked ${bare}`);
  };

  setLocation('/search', 'q=naruto');
  const rendered = render(SearchPage);
  await lastAttempt();
  await flush();

  expect(searchCalls(calls)).toEqual([
    '/api/search/movies?q=naruto',
    '/api/search/tv?q=naruto',
    '/api/search/music?q=naruto&limit=20',
    '/api/search/music?q=naruto&limit=20',
  ]);
  expect(movies()).toEqual([]);
  expect(tv().map((row) => row.title)).toEqual(['Naruto']);
  expect(music().map((row) => row.title)).toEqual(['Naruto Main Theme']);

  // The Movies section disappears entirely; the TV section keeps the series,
  // and the song stays in its own Music section.
  expect(rendered.container.querySelector('[data-testid="rows-movies"]')).toBeNull();
  const tvSection = rendered.container.querySelector('[data-testid="rows-tv"]');
  expect(tvSection).toBeTruthy();
  const tvCards = rendered.container.querySelectorAll('[data-testid="poster-card"][data-kind="tv"]');
  expect(tvCards.length).toBe(1);
  expect((tvSection?.textContent ?? '')).toContain('Naruto');
  const musicSection = rendered.container.querySelector('[data-testid="rows-music"]');
  expect(musicSection?.textContent ?? '').toContain('Naruto Main Theme');
  expect((tvSection?.textContent ?? '')).not.toContain('Main Theme');
  globalThis.fetch = realFetch;
});

test('a music download posts the row\'s own identity, cover and album_id, with a toast', async () => {
  // The row names a recording the source already knew (source_id) and carries
  // its own cover and album_id, so the downloaded file keeps its artwork.
  tvDown = false;
  musicDown = false;
  const calls: string[] = [];
  serve(calls);
  clearToasts();
  setLocation('/search', 'q=dune');
  const rendered = render(SearchPage);
  await lastAttempt();
  await settle(() => rendered.container.querySelector('[data-testid="music-download"]') !== null);

  const button = rendered.container.querySelector('[data-testid="music-download"]') as HTMLButtonElement;
  fireEvent.click(button);
  await settle(() => trackBodies.length > 0);
  expect(trackBodies).toHaveLength(1);
  expect(trackBodies[0]).toMatchObject({
    source_id: 'TRK1',
    album: 'Singles',
    track_number: 1,
    title: 'Dune',
    source: 'deezer',
    cover: 'https://cd.al/dune.jpg',
    album_id: 'ALB1',
  });
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('info');
  expect(toasts().at(-1)?.message).toContain('Duney Soh');
  globalThis.fetch = realFetch;
});

test('a failed music download reports the refusal as an error toast', async () => {
  tvDown = false;
  musicDown = false;
  const calls: string[] = [];
  serve(calls);
  trackResult = { status: 'failed', reason: 'no audio within 3s of the expected 3:30' };
  clearToasts();
  setLocation('/search', 'q=dune');
  const rendered = render(SearchPage);
  await settle(() => rendered.container.querySelector('[data-testid="music-download"]') !== null);
  fireEvent.click(rendered.container.querySelector('[data-testid="music-download"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('error');
  expect(toasts().at(-1)?.message).toContain('no audio within 3s');
  globalThis.fetch = realFetch;
});

test('Get album on an album row downloads it with a busy state and toast', async () => {
  tvDown = false;
  musicDown = false;
  const calls: string[] = [];
  serve(calls);
  // An album rides in the same payload: the tab offers the batch download.
  musicResponseOverride = {
    ...musicPayload,
    tracks: [],
    albums: [
      {
        source: 'deezer', playlist_id: 'A1', name: 'Dune Soundtrack', kind: 'album',
        url: 'https://www.deezer.com/album/A1', cover: '', tracks: [], complete: true, track_count: 2,
      },
    ],
  };
  holdAlbumDownload = true;
  clearToasts();
  setLocation('/search', 'q=soundtrack');
  const rendered = render(SearchPage);
  await settle(() => rendered.container.querySelector('[data-testid="music-download"]') !== null);

  const button = rendered.container.querySelector('[data-testid="music-download"]') as HTMLButtonElement;
  expect(button.textContent?.trim()).toBe('Get album');
  fireEvent.click(button);
  await settle(() => rendered.container.querySelector('[data-testid="music-download"]')?.textContent?.includes('Getting...') === true);
  expect((rendered.container.querySelector('[data-testid="music-download"]') as HTMLButtonElement).disabled).toBe(true);

  releaseAlbumDownload?.(albumDownloadResult);
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('info');
  expect(toasts().at(-1)?.message).toContain('All 2 tracks of Dune Soundtrack');
  await settle(() => downloadBodies.length > 0);
  expect(downloadBodies[0]).toEqual({ url: 'https://www.deezer.com/album/A1' });
  globalThis.fetch = realFetch;
});

test('Watch on a playlist row creates a watch; a conflict surfaces as a toast', async () => {
  tvDown = false;
  musicDown = false;
  const calls: string[] = [];
  serve(calls);
  musicResponseOverride = {
    ...musicPayload,
    tracks: [],
    playlists: [
      {
        source: 'deezer', playlist_id: 'P9', name: 'Desert Waves', kind: 'playlist',
        url: 'https://www.deezer.com/playlist/P9', cover: '', tracks: [], complete: true, track_count: 2,
      },
    ],
  };
  clearToasts();
  setLocation('/search', 'q=waves');
  const rendered = render(SearchPage);
  await settle(() => rendered.container.querySelector('[data-testid="music-download"]') !== null);

  const button = rendered.container.querySelector('[data-testid="music-download"]') as HTMLButtonElement;
  expect(button.textContent?.trim()).toBe('Watch');
  fireEvent.click(button);
  await settle(() => playlistPosts.length > 0);
  expect(playlistPosts[0]).toMatchObject({ url: 'https://www.deezer.com/playlist/P9' });
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('info');
  expect(toasts().at(-1)?.message).toContain('Watching');

  // A second watch of the same link is a conflict, not a crash: the 409's
  // detail becomes the toast.
  playlistPostConflict = true;
  clearToasts();
  fireEvent.click(rendered.container.querySelector('[data-testid="music-download"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('error');
  expect(toasts().at(-1)?.message).toContain('already watched');
  globalThis.fetch = realFetch;
});

test('identically titled search tracks render without duplicate-key errors', async () => {
  tvDown = false;
  musicDown = false;
  const calls: string[] = [];
  globalThis.fetch = (path: string) => {
    const parts = path.split('?');
    const bare = parts[0];
    calls.push(path);
    const respond = (body: unknown) => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(body),
    });
    if (bare === '/api/search/movies') return respond([]);
    if (bare === '/api/search/tv') return respond([]);
    if (bare === '/api/search/music') {
      return respond({
        ...musicPayload,
        // Same source_id and title, different source: the old key scheme
        // collided here and could crash the whole list.
        tracks: [
          musicPayload.tracks[0],
          { ...musicPayload.tracks[0], source: 'spotify', source_id: 'TRK1', artist: 'Other Dune' },
        ],
      });
    }
    if (bare === '/api/library') return respond(libraryPayload);
    throw new Error(`unmocked ${bare}`);
  };
  setLocation('/search', 'q=twin');
  const rendered = render(SearchPage);
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-title"]').length === 2);
  const titles = Array.from(rendered.container.querySelectorAll('[data-testid="music-title"]')).map(
    (node) => node.textContent?.trim(),
  );
  expect(titles).toEqual(['Dune', 'Dune']);
  globalThis.fetch = realFetch;
});
