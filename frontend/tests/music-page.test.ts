// The music section: three URL-driven chart tabs, genre chips, inline
// collection detail and explicit search controls. Repair lives in Settings;
// nothing here asks for a credential and one failed source costs only its tab.
import { fireEvent, render } from '@testing-library/svelte';
import { expect, test } from 'vitest';
import MusicPage from '../src/components/MusicPage.svelte';
import { currentPath, pathFor, route, setLocation } from '../src/lib/router.svelte';
import { chartError, chartRows, loadStatus, searchRows, status } from '../src/lib/stores/music.svelte';
import { clearToasts, toasts } from '../src/lib/stores/ui.svelte';
import { invalidate as invalidateWatchList, watches as watchedPlaylists } from '../src/lib/stores/playlists.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
  window: Window & typeof globalThis;
};

const realFetch = globalThis.fetch;

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries = 24): Promise<void> => {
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

const offline = (detail: string, status: number) => ({
  ok: false,
  status,
  statusText: 'Bad Gateway',
  text: async () => JSON.stringify({ detail }),
});

const SPOTIFY_LINK = 'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M';
const DEEZER_PLAYLIST_URL = 'https://www.deezer.com/playlist/P1';
const GENRES = [
  { id: '0', name: 'All' },
  { id: '132', name: 'Pop' },
];

const TRACK_A = {
  source: 'deezer', source_id: 'T1', artist: 'Aurora', album: 'Singles', title: 'Woken',
  duration_ms: 210_000, cover: 'https://cd.al/woken.jpg', order: 1, media_type: 'music',
};
const TRACK_B = {
  source: 'spotify', source_id: 'T2', artist: 'Kanye West', album: 'Donda', title: 'O Holy Child',
  track_number: 3, duration_ms: 154_500, cover: '', media_type: 'music',
};
const POP_TRACK = {
  source: 'deezer', source_id: 'T3', artist: 'Pop Act', album: 'Pop Hits', title: 'Pop Only',
  duration_ms: 180_000, cover: 'https://cd.al/pop.jpg', order: 1, media_type: 'music',
};
const PLAYLIST = {
  source: 'deezer', playlist_id: 'P1', name: 'Deezer Pop', kind: 'playlist',
  url: DEEZER_PLAYLIST_URL, cover: 'https://cd.al/playlist.jpg', tracks: [], complete: true,
};
const ALBUM = {
  source: 'deezer', playlist_id: 'A1', name: 'Singles', kind: 'album',
  url: 'https://www.deezer.com/album/A1', cover: 'https://cd.al/album.jpg', tracks: [], complete: true,
};
const POP_PLAYLIST = { ...PLAYLIST, playlist_id: 'P132', name: 'Pop Edition' };

function chartBody(kind: string, genre: string, useGenrePayload: boolean, errors: Record<string, string> = {}): Record<string, unknown> {
  const genreItems = kind === 'songs' ? [POP_TRACK] : kind === 'albums' ? [ALBUM] : [POP_PLAYLIST];
  const globalItems =
    kind === 'songs'
      ? (chartSongsOverride ?? [TRACK_A, TRACK_B])
      : kind === 'albums'
        ? [ALBUM]
        : [PLAYLIST];
  const items = genre !== '0' && useGenrePayload ? genreItems : globalItems;
  return {
    kind, genre, items,
    tracks: kind === 'songs' ? items : [],
    albums: kind === 'albums' ? items : [],
    playlists: kind === 'playlists' ? items : [],
    genres: GENRES,
    errors,
  };
}

const searchBody = {
  mode: 'search',
  tracks: [{
    source: 'deezer', source_id: 'S1', artist: 'Duney Soh', album: 'Singles', title: 'Dune',
    duration_ms: 190_000, cover: 'https://cd.al/dune.jpg', order: 1, media_type: 'music',
  }],
  albums: [], playlists: [], errors: {},
};
const linkBody = {
  mode: 'link',
  playlist: {
    source: 'spotify', playlist_id: '37i9dQZF1DXcBWIGoYBM5M', name: 'Today’s Top Hits', kind: 'playlist',
    url: SPOTIFY_LINK, cover: '', complete: true, tracks: [TRACK_A],
  },
  tracks: [TRACK_A], albums: [], playlists: [], errors: {},
};
const statusBody = {
  spotify: { status: 'ok', detail: 'embed reads fine' },
  deezer: { status: 'offline', detail: 'api returned 502' },
};

const DETAIL_TRACKS = [
  {
    source: 'deezer', source_id: 'D1', artist: 'Grimes', album: 'Hit Maker', title: 'Ascent Of Man',
    duration_ms: 172_000, cover: 'https://cd.al/ascent.jpg', order: 1, media_type: 'music',
  },
  {
    source: 'spotify', source_id: 'D2', artist: 'Aurora', album: 'Singles', title: 'Woken',
    duration_ms: 210_000, cover: '', order: 2, media_type: 'music',
  },
];

type Deferred = { promise: Promise<unknown>; release: (body: unknown) => void };
function deferred(): Deferred {
  let release!: (body: unknown) => void;
  const promise = new Promise<unknown>((resolve) => {
    // Resolve with the fetch-shaped response `request()` expects.
    release = (body: unknown) => resolve(respond(body));
  });
  return { promise, release };
}

let calls: string[] = [];
let chartDownKind: string | null = null;
let postedBodies: unknown[] = [];
let chartSongsOverride: Array<Record<string, unknown>> | null = null;
let useGenrePayload = false;
let detailDown = false;
let detailBody: Record<string, unknown>;
let detailComplete = true;
let trackResult: Record<string, unknown>;
let previewResult: Record<string, unknown>;
let downloadResult: Record<string, unknown>;
let watchRows: Array<Record<string, unknown>>;
let watchConflict = false;
let deferredDownload: Deferred | null = null;
let deferredWatch: Deferred | null = null;
let deferredSearch: Deferred | null = null;

function serve(): void {
  calls = [];
  postedBodies = [];
  chartDownKind = null;
  chartSongsOverride = null;
  useGenrePayload = false;
  detailDown = false;
  detailComplete = true;
  trackResult = { status: 'downloaded', path: 'downloads/music/Aurora/Singles/01 - Woken.m4a' };
  previewResult = {
    status: 'ready', url: '/api/music/preview/clip/preview-T1.webm', seconds: 30, source_id: 'T1',
  };
  downloadResult = {
    status: 'done',
    playlist: { name: 'Deezer Pop', cover: '', url: DEEZER_PLAYLIST_URL },
    downloaded: 2,
    failed: 0,
    results: DETAIL_TRACKS.map((row) => ({ title: row.title, status: 'downloaded', path: `music/${row.title}.mp3` })),
  };
  detailBody = {
    playlist: { ...PLAYLIST, tracks: [], complete: true },
    tracks: DETAIL_TRACKS,
  };
  watchRows = [];
  watchConflict = false;
  deferredDownload = null;
  deferredWatch = null;
  deferredSearch = null;
  invalidateWatchList();
  setLocation('/music', '');
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    calls.push(path);
    if (options?.body !== undefined) {
      try {
        postedBodies.push(JSON.parse(String(options.body)));
      } catch {
        postedBodies.push(options.body);
      }
    }
    const [bare, queryPart = ''] = path.split('?');
    if (bare === '/api/music/charts') {
      const params = new URLSearchParams(queryPart);
      const kind = params.get('kind') ?? 'songs';
      const genre = params.get('genre') ?? '0';
      if (chartDownKind === kind) return offline('Deezer chart read failed', 502);
      return respond(chartBody(kind, genre, useGenrePayload));
    }
    if (bare === '/api/music/search') {
      if (deferredSearch) return deferredSearch.promise as never;
      return respond(queryPart.includes('open.spotify.com') ? linkBody : searchBody);
    }
    if (bare === '/api/music/playlist') {
      if (detailDown) return offline('collection read refused', 502);
      return respond({ ...detailBody, playlist: { ...detailBody.playlist as object, complete: detailComplete } });
    }
    if (bare === '/api/music/track') return respond(trackResult);
    if (bare === '/api/music/preview') return respond(previewResult);
    if (bare === '/api/music/playlist/download') {
      return deferredDownload ? deferredDownload.promise as never : respond(downloadResult);
    }
    if (bare === '/api/music/status') return respond(statusBody);
    if (bare === '/api/library') return respond({ movies: [], shows: [], music: [], syncing: false });
    if (bare === '/api/playlists') {
      if (String(options?.method ?? 'GET').toUpperCase() === 'POST') {
        if (deferredWatch) return deferredWatch.promise as never;
        if (watchConflict) {
          return {
            ok: false, status: 409, statusText: 'Conflict',
            text: async () => JSON.stringify({ detail: "'Deezer Pop' is already watched" }),
          };
        }
        return respond({
          status: 'watching',
          watch: {
            id: 7, source: 'deezer', kind: 'playlist', ref: 'P1', url: DEEZER_PLAYLIST_URL,
            name: 'Deezer Pop', interval_minutes: 1440, enabled: 1, last_checked_at: null,
            track_count: 98, done: 0, failed: 0, pending: 98, playlist_file: '',
          },
        });
      }
      return respond(watchRows);
    }
    throw new Error(`unmocked ${bare}`);
  };
}

const text = (container: HTMLElement, testid: string): string =>
  (container.querySelector(`[data-testid="${testid}"]`)?.textContent ?? '').replace(/\s+/g, ' ').trim();

const titles = (container: HTMLElement, selector: string): string[] =>
  [...container.querySelectorAll(selector)].map((node) => (node.textContent ?? '').trim());

async function mount(path = '/music', search = '', prepare?: () => void) {
  serve();
  // Flags must be set after serve() resets the fixtures, before the first
  // chart request leaves the component.
  prepare?.();
  setLocation(path, search);
  const rendered = render(MusicPage);
  await settle(() => calls.some((path) => path.startsWith('/api/music/charts')));
  return rendered;
}

test('Music opens on the ordered Songs chart with its own art and no curated rail', async () => {
  const rendered = await mount();
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);

  expect(titles(rendered.container, '[data-testid="chart-row"] [data-testid="track-title"]')).toEqual(['Woken', 'O Holy Child']);
  expect(text(rendered.container, 'track-duration')).toBe('3:30');
  expect(text(rendered.container, 'track-artist')).toContain('Aurora · Singles');
  const covers = rendered.container.querySelectorAll('[data-testid="track-cover"]');
  expect(covers.length).toBe(1);
  expect(covers[0].getAttribute('src')).toBe('https://cd.al/woken.jpg');
  const fallbacks = rendered.container.querySelectorAll('[data-testid="track-cover-fallback"]');
  expect(fallbacks.length).toBe(1);
  expect(fallbacks[0].textContent?.trim()).toBe('OH');
  expect(rendered.container.querySelector('[data-testid="curated-rail"]')).toBeNull();
  expect(rendered.container.textContent).not.toContain('Curated');
  expect(rendered.container.querySelector('[data-testid="music-tab"][data-tab="songs"]')?.getAttribute('aria-selected')).toBe('true');
  globalThis.fetch = realFetch;
});

test('tabs round-trip through the URL and chart cards keep chart order', async () => {
  const rendered = await mount();
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);

  fireEvent.click(rendered.container.querySelector('[data-testid="music-tab"][data-tab="playlists"]'));
  await settle(() => calls.some((path) => path.includes('kind=playlists')));
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  expect(route()?.params.tab).toBe('playlists');
  expect(pathFor('music', { tab: 'playlists' })).toBe('/music?tab=playlists');
  expect(text(rendered.container, 'playlist-title')).toBe('Deezer Pop');
  expect(text(rendered.container, 'playlist-meta')).toContain('Deezer');

  setLocation('/music', 'tab=albums&genre=132');
  await settle(() => calls.some((path) => path.includes('kind=albums') && path.includes('genre=132')));
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  expect(rendered.container.querySelector('[data-testid="music-tab"][data-tab="albums"]')?.getAttribute('aria-selected')).toBe('true');
  expect(rendered.container.querySelector('[data-testid="music-genre"][data-genre="132"]')?.getAttribute('aria-pressed')).toBe('true');
  expect(text(rendered.container, 'playlist-title')).toBe('Singles');
  globalThis.fetch = realFetch;
});

test('genre chips reload the active tab and All restores the global chart', async () => {
  const rendered = await mount('/music', 'tab=songs', () => {
    useGenrePayload = true;
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);

  fireEvent.click(rendered.container.querySelector('[data-testid="music-genre"][data-genre="132"]'));
  await settle(() => route()?.params.genre === '132');
  await settle(() => text(rendered.container, 'track-title') === 'Pop Only');
  expect(calls.some((path) => path === '/api/music/charts?kind=songs&genre=132&limit=30')).toBe(true);

  fireEvent.click(rendered.container.querySelector('[data-testid="music-genre"][data-genre="0"]'));
  await settle(() => route()?.params.genre === undefined);
  await settle(() => text(rendered.container, 'track-title') === 'Woken');
  expect(route()?.params.tab).toBe('songs');
  expect(route()?.params.genre).toBeUndefined();
  globalThis.fetch = realFetch;
});

test('one failed chart tab retries alone and leaves the other tabs intact', async () => {
  const rendered = await mount('/music', 'tab=playlists', () => {
    chartDownKind = 'playlists';
  });
  await settle(() => chartError('playlists', '0') !== null);
  await settle(() => rendered.container.querySelector('[data-testid="error-chart"]') !== null);

  expect(chartError('songs', '0')).toBe(null);
  expect(text(rendered.container, 'error-chart-message')).toContain('HTTP 502');
  expect(rendered.container.querySelector('[data-testid="music-chart-grid"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="error-curated"]')).toBeNull();

  calls = [];
  chartDownKind = null;
  fireEvent.click(rendered.container.querySelector('[data-testid="retry-chart"]'));
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  expect(calls).toEqual(['/api/music/charts?kind=playlists&genre=0&limit=30']);
  globalThis.fetch = realFetch;
});

test('a playlist card opens an inline detail with its own tracks and playlist-only monitor', async () => {
  const rendered = await mount('/music', 'tab=playlists');
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-detail"]') !== null);

  expect(text(rendered.container, 'collection-detail-name')).toBe('Deezer Pop');
  expect(rendered.container.querySelector('[data-testid="collection-detail-cover"]')?.getAttribute('src')).toBe('https://cd.al/playlist.jpg');
  expect(rendered.container.querySelector('[data-testid="collection-monitor"]')).not.toBeNull();
  expect((rendered.container.querySelector('[data-testid="collection-interval"]') as HTMLSelectElement)?.value).toBe('1440');
  // The detail's track list is the shared Spotify-style discovery table.
  await settle(() => rendered.container.querySelectorAll('[data-testid="discovery-track-row"]').length === 2);
  expect(titles(rendered.container, '[data-testid="discovery-track-row"] [data-testid="discovery-track-title"]')).toEqual(['Ascent Of Man', 'Woken']);
  expect(titles(rendered.container, '[data-testid="discovery-track-row"] [data-testid="discovery-track-number"]')).toEqual(['1', '2']);
  expect(titles(rendered.container, '[data-testid="discovery-track-row"] [data-testid="discovery-track-album"]')).toEqual(['Hit Maker', 'Singles']);
  expect(titles(rendered.container, '[data-testid="discovery-track-row"] [data-testid="discovery-track-time"]')).toEqual(['2:52', '3:30']);
  const covers = rendered.container.querySelectorAll('[data-testid="discovery-track-row"] [data-testid="discovery-track-cover"]');
  expect(covers[0].getAttribute('src')).toBe('https://cd.al/ascent.jpg');
  expect(rendered.container.querySelectorAll('[data-testid="discovery-track-row"] [data-testid="discovery-track-cover-fallback"]').length).toBe(1);

  fireEvent.click(rendered.container.querySelector('[data-testid="collection-back"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-detail"]') === null);
  expect(rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length).toBe(1);
  globalThis.fetch = realFetch;
});

test('an album detail offers download all but no monitor action', async () => {
  const rendered = await mount('/music', 'tab=albums');
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-detail"]') !== null);
  expect(text(rendered.container, 'collection-detail-name')).toBe('Singles');
  expect(rendered.container.querySelector('[data-testid="collection-download-all"]')).not.toBeNull();
  expect(rendered.container.querySelector('[data-testid="collection-monitor"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="collection-interval"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('a partial or failed collection read is stated instead of implied complete', async () => {
  const rendered = await mount('/music', 'tab=playlists', () => {
    detailComplete = false;
    detailBody = { playlist: { ...PLAYLIST, tracks: [], complete: false }, tracks: [DETAIL_TRACKS[0]] };
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-incomplete"]') !== null);
  expect(text(rendered.container, 'collection-incomplete')).toContain('Incomplete read');
  expect(text(rendered.container, 'collection-track-count')).toContain('1 track');

  fireEvent.click(rendered.container.querySelector('[data-testid="collection-back"]'));
  detailDown = true;
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-read-error"]') !== null);
  expect(text(rendered.container, 'collection-read-error')).toContain('collection read refused');
  expect((rendered.container.querySelector('[data-testid="collection-download-all"]') as HTMLButtonElement).disabled).toBe(true);
  globalThis.fetch = realFetch;
});

test('a watched collection shows its badge and reusing a watch reports it', async () => {
  const rendered = await mount('/music', 'tab=playlists', () => {
    watchRows = [{
      id: 7, source: 'deezer', kind: 'playlist', ref: 'P1', url: DEEZER_PLAYLIST_URL,
      name: 'Deezer Pop', interval_minutes: 1440, enabled: 1, last_checked_at: null,
      track_count: 98, done: 41, failed: 2, pending: 55, playlist_file: '',
    }];
  });
  await settle(() => watchedPlaylists().length === 1 && rendered.container.querySelector('[data-testid="watched-badge"]') !== null);

  const badge = rendered.container.querySelector('[data-testid="watched-badge"]');
  expect(text(rendered.container, 'watched-badge')).toBe('Watched · 41/98 downloaded');
  expect(badge?.getAttribute('aria-label')).toContain('41 of 98 tracks downloaded');
  setLocation('/music', 'tab=playlists');
  fireEvent.click(badge);
  await settle(() => route()?.view === 'playlists');
  expect(currentPath()).toBe('/playlists');

  setLocation('/music', 'tab=playlists');
  await settle(() => rendered.container.querySelector('[data-testid="collection-open"]') !== null);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-monitor"]') !== null);
  watchConflict = true;
  clearToasts();
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-monitor"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('info');
  expect(toasts().at(-1)?.message).toContain('Already watched');
  expect(toasts().at(-1)?.message).toContain('41 of 98');
  expect(text(rendered.container, 'collection-monitor-result')).toContain('Already watched');
  globalThis.fetch = realFetch;
});

test('download all shows a busy state and reports failed tracks in the detail', async () => {
  const rendered = await mount('/music', 'tab=playlists', () => {
    deferredDownload = deferred();
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-download-all"]') !== null);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-download-all"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-download-busy"]') !== null);
  expect((rendered.container.querySelector('[data-testid="collection-download-all"]') as HTMLButtonElement).disabled).toBe(true);

  // Default call starts the background job without ?wait=true and reports it inline.
  expect(calls.some((path) => path === '/api/music/playlist/download')).toBe(true);
  deferredDownload.release({ status: 'started', playlist: { name: 'Deezer Pop' } });
  await settle(() => rendered.container.querySelector('[data-testid="collection-download-result"]') !== null);
  expect(text(rendered.container, 'collection-download-result')).toContain('Started downloading Deezer Pop');
  globalThis.fetch = realFetch;
});

test('collection detail marks tracks already in the music library as In Library', async () => {
  const { refresh: refreshLibrary, invalidate: invalidateLibrary } = await import('../src/lib/stores/library.svelte');
  serve();
  const baseFetch = globalThis.fetch;
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    if (path.split('?')[0] === '/api/library') {
      return respond({
        movies: [],
        shows: [],
        music: [
          {
            name: 'Grimes - Hit Maker',
            title: 'Ascent Of Man',
            artist: 'Grimes',
            album: 'Hit Maker',
            track_number: 1,
            year: null,
            path: 'Grimes/Hit Maker/01 - Ascent Of Man.m4a',
            file_count: 1,
            size_mb: 3.1,
            primary_ext: 'm4a',
            cover: '',
            watch_id: 0,
            watch_name: '',
            source: 'deezer',
            source_id: 'D1',
            duration_ms: 172_000,
            media_type: 'music',
            seeding: false,
            poster: '',
          },
        ],
        syncing: false,
      });
    }
    return baseFetch(path, options);
  };
  invalidateLibrary();
  await refreshLibrary();
  setLocation('/music', 'tab=playlists');
  const rendered = render(MusicPage);
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelectorAll('[data-testid="discovery-track-row"]').length === 2);

  const rows = rendered.container.querySelectorAll('[data-testid="discovery-track-row"]');
  expect(rows[0].querySelector('[data-testid="discovery-track-in-library"]')).not.toBeNull();
  expect(rows[0].querySelector('[data-testid="discovery-track-download"]')).toBeNull();
  expect(rows[1].querySelector('[data-testid="discovery-track-download"]')).not.toBeNull();
  invalidateLibrary();
  globalThis.fetch = realFetch;
});

test('monitor uses the chosen interval and shows a busy state', async () => {
  const rendered = await mount('/music', 'tab=playlists', () => {
    deferredWatch = deferred();
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="music-collection-card"]').length === 1);
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-open"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-interval"]') !== null);
  const select = rendered.container.querySelector('[data-testid="collection-interval"]') as HTMLSelectElement;
  await fireEvent.change(select, { target: { value: '360' } });
  fireEvent.click(rendered.container.querySelector('[data-testid="collection-monitor"]'));
  await settle(() => rendered.container.querySelector('[data-testid="collection-monitor-busy"]') !== null);

  deferredWatch.release({
    status: 'watching',
    watch: { id: 8, name: 'Deezer Pop', url: DEEZER_PLAYLIST_URL, done: 0, track_count: 2 },
  });
  await settle(() => rendered.container.querySelector('[data-testid="collection-monitor-result"]') !== null);
  expect(text(rendered.container, 'collection-monitor-result')).toContain('every 360 minutes');
  expect(postedBodies.some((body) => (body as Record<string, unknown>).interval_minutes === 360)).toBe(true);
  globalThis.fetch = realFetch;
});

test('a pasted link opens its own detail at the top, before the chart', async () => {
  const rendered = await mount('/music', '', () => {
    detailBody = { playlist: { ...linkBody.playlist, complete: true }, tracks: DETAIL_TRACKS };
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);

  const field = rendered.container.querySelector('[data-testid="music-query-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  // The search submits on Enter now: a blur/change alone never searches.
  await fireEvent.keyDown(field, { key: 'Enter' });
  await settle(() => searchRows().length > 0);
  await settle(() => text(rendered.container, 'collection-detail-name') === 'Today’s Top Hits');

  expect(calls.some((path) => path.startsWith('/api/music/search?q='))).toBe(true);
  expect(rendered.container.querySelectorAll('[data-testid="music-search-row"]').length).toBe(1);
  expect(rendered.container.querySelector('[data-testid="search-cover"]')?.getAttribute('src')).toBe('https://cd.al/woken.jpg');
  expect(rendered.container.querySelector('[data-testid="collection-download-all"]')).not.toBeNull();
  expect(rendered.container.querySelector('[data-testid="collection-monitor"]')).not.toBeNull();

  const results = rendered.container.querySelector('[data-testid="music-search-results"]');
  const chart = rendered.container.querySelector('[data-testid="music-chart"]');
  expect(results && chart ? (results.compareDocumentPosition(chart) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 : false).toBe(true);
  globalThis.fetch = realFetch;
});

test('a failed download explains itself on the row that asked for it', async () => {
  const rendered = await mount('/music', '', () => {
    trackResult = { status: 'failed', reason: 'no audio within 3s of the expected 3:30' };
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="track-download"]').length > 0);
  clearToasts();
  fireEvent.click(rendered.container.querySelector('[data-testid="track-download"]'));
  await settle(() => rendered.container.querySelector('[data-testid="track-action-error"]') !== null);
  expect(text(rendered.container, 'track-action-error')).toContain('no audio within 3s');
  expect(toasts().at(-1)?.kind).toBe('error');
  globalThis.fetch = realFetch;
});

test('a row can be heard before download, and a refusal costs only that row', async () => {
  const rendered = await mount();
  await settle(() => rendered.container.querySelectorAll('[data-testid="track-preview"]').length > 0);
  fireEvent.click(rendered.container.querySelector('[data-testid="track-preview"]'));
  await settle(() => rendered.container.querySelector('[data-testid="track-audio"]') !== null);
  expect(rendered.container.querySelector('[data-testid="track-audio"]')?.getAttribute('src')).toBe('/api/music/preview/clip/preview-T1.webm');
  expect(rendered.container.querySelector('[data-testid="track-download"]')).toBeTruthy();

  previewResult = { status: 'unavailable', reason: 'YouTube refused the request as a bot' };
  fireEvent.click(rendered.container.querySelector('[data-testid="track-preview"]'));
  await settle(() => text(rendered.container, 'preview-unavailable').includes('bot'));
  expect(rendered.container.querySelector('[data-testid="track-audio"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="track-download"]')).toBeTruthy();
  globalThis.fetch = realFetch;
});

test('the playlist watches button opens /playlists', async () => {
  const rendered = await mount();
  fireEvent.click(rendered.container.querySelector('[data-testid="music-watches-link"]'));
  await settle(() => route()?.view === 'playlists');
  expect(currentPath()).toBe('/playlists');
  globalThis.fetch = realFetch;
});

test('the source strip names which sites answered', async () => {
  const rendered = await mount();
  await loadStatus();
  await settle(() => Object.keys(status()).length > 0);
  const chips = rendered.container.querySelectorAll('[data-testid="source-state"]');
  expect(chips.length).toBe(2);
  expect(chips[0].getAttribute('data-source')).toBe('spotify');
  expect(chips[0].getAttribute('data-state')).toBe('ok');
  expect(chips[1].getAttribute('data-state')).toBe('offline');
  globalThis.fetch = realFetch;
});

test('the discovery header no longer offers repair: it lives in Settings', async () => {
  const rendered = await mount();
  expect(rendered.container.querySelector('[data-testid="music-repair"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="music-repair-report"]')).toBeNull();
  expect(rendered.container.textContent).not.toContain('Repair existing music');
  globalThis.fetch = realFetch;
});

test('search submits on Enter or the Search button, never on blur', async () => {
  const rendered = await mount();
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);
  const field = rendered.container.querySelector('[data-testid="music-query-input"]') as HTMLInputElement;

  // Typing and leaving the field must not fire a query nobody asked for.
  await fireEvent.input(field, { target: { value: 'Dune' } });
  fireEvent.change(field);
  fireEvent.blur(field);
  await flush();
  expect(calls.some((path) => path.startsWith('/api/music/search'))).toBe(false);

  // Enter submits.
  await fireEvent.keyDown(field, { key: 'Enter' });
  await settle(() => calls.some((path) => path.startsWith('/api/music/search?q=Dune')));

  // The Search button submits the current text; Clear empties it and resets.
  calls = [];
  await fireEvent.click(rendered.container.querySelector('[data-testid="music-search-submit"]'));
  await settle(() => calls.some((path) => path.startsWith('/api/music/search?q=Dune')));

  await fireEvent.click(rendered.container.querySelector('[data-testid="music-search-clear"]'));
  await settle(() => searchRows().length === 0);
  expect(field.value).toBe('');
  expect(rendered.container.querySelector('[data-testid="music-search-results"]')).toBeNull();
  expect(calls.some((path) => path.startsWith('/api/music/search'))).toBe(false);
  globalThis.fetch = realFetch;
});

test('the search field shows a loading indicator while a query is in flight', async () => {
  const rendered = await mount('/music', '', () => {
    deferredSearch = deferred();
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);
  const field = rendered.container.querySelector('[data-testid="music-query-input"]') as HTMLInputElement;
  await fireEvent.input(field, { target: { value: 'Dune' } });
  await fireEvent.keyDown(field, { key: 'Enter' });
  await settle(() => rendered.container.querySelector('[data-testid="music-search-busy"]') !== null);
  expect((rendered.container.querySelector('[data-testid="music-search-submit"]') as HTMLButtonElement).disabled).toBe(true);

  deferredSearch?.release(searchBody);
  await settle(() => rendered.container.querySelector('[data-testid="music-search-busy"]') === null);
  expect((rendered.container.querySelector('[data-testid="music-search-submit"]') as HTMLButtonElement).disabled).toBe(false);
  globalThis.fetch = realFetch;
});

test('identically titled tracks never collide on a duplicate key', async () => {
  const twin = {
    source: 'spotify', source_id: 'T1', artist: 'Other Act', album: 'Different', title: 'Woken',
    duration_ms: 120_000, cover: '', media_type: 'music',
  };
  const rendered = await mount('/music', '', () => {
    // Same source_id and title from a different source: the old key scheme
    // (source_id || title) collided and could crash the list.
    chartSongsOverride = [TRACK_A, twin];
  });
  await settle(() => rendered.container.querySelectorAll('[data-testid="chart-row"]').length === 2);
  expect(titles(rendered.container, '[data-testid="chart-row"] [data-testid="track-title"]')).toEqual(['Woken', 'Woken']);
  expect(titles(rendered.container, '[data-testid="chart-row"] [data-testid="track-artist"]')).toEqual(['Aurora · Singles', 'Other Act · Different']);
  globalThis.fetch = realFetch;
});
