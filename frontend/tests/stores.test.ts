import { expect, test } from 'vitest';
import { acceptMessage, backendDown, closeSocket, openSocket, queueCount, refreshFromRest, retryDelayMs, statusGroup, torrents, totalDownloadRate, totalUploadRate, wsConnected } from '../src/lib/stores/queue.svelte';
import { fetchStatus } from '../src/lib/stores/auth.svelte';
import {
  findMovie,
  invalidate,
  invalidateMusicTree,
  isCached,
  libraryCount,
  loadMusicTree,
  localMatches,
  musicTree,
  musicTreeError,
  musicTreeLoading,
  refresh,
  seededTitles,
} from '../src/lib/stores/library.svelte';
import {
  activeChart,
  chartError,
  chartRows,
  genres,
  loadChart,
  refresh as refreshMusic,
  retryChart,
} from '../src/lib/stores/music.svelte';
import {
  askConfirmation,
  clearToasts,
  closeDrawer,
  confirmation,
  drawer,
  openDrawer,
  palette,
  pushToast,
  recentSearches,
  rememberSearch,
  answerConfirmation,
  setDrawerReleases,
  setPalette,
  setSidebarCollapsed,
  sidebarCollapsed,
  toasts,
} from '../src/lib/stores/ui.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
  WebSocket?: (url: string) => Record<string, unknown>;
  location?: { protocol: string; host: string };
  localStorage?: {
    getItem: (key: string) => string | null;
    setItem: (key: string, value: string) => void;
  };
  setTimeout: (callback: () => void, ms: number) => unknown;
};

const realFetch = globalThis.fetch;
const realWebSocket = globalThis.WebSocket;

function installFetch(routes: Record<string, unknown>, calls: string[]): void {
  globalThis.fetch = (path: string) => {
    const [bare] = path.split('?');
    calls.push(path);
    if (bare in routes) {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(routes[bare]) };
    }
    throw new Error('unmocked path');
  };
}

function restore(): void {
  globalThis.fetch = realFetch;
}

test('queue snapshot drives aggregate rates', async () => {
  acceptMessage(JSON.stringify({
    timestamp: 1_700_000_000,
    torrents: [
      { hash: 'a', status: 'Downloading', status_code: 4, progress: 50, size: 1000, downloaded: 500, rate_download: 250, rate_upload: 0, seeds: 5, leechers: 2, uploaded: 0, ratio: 0, eta: 200, filename: 'A', error: null },
      { hash: 'b', status: 'Seeding', status_code: 6, progress: 100, size: 2000, downloaded: 2000, rate_download: 0, rate_upload: 40, seeds: 9, leechers: 1, uploaded: 100, ratio: 0.05, eta: null, filename: 'B', error: null },
    ],
  }));
  expect(queueCount()).toBe(2);
  expect(totalDownloadRate()).toBe(250);
  expect(totalUploadRate()).toBe(40);
  expect(statusGroup(torrents()[0])).toBe('active');
  expect(statusGroup(torrents()[1])).toBe('seeding');
  expect(statusGroup({ status: 'Paused', status_code: 0 })).toBe('paused');
  acceptMessage(JSON.stringify({ timestamp: 1, torrents: [] }));
  expect(totalDownloadRate()).toBe(0);
});

test('backoff doubles per failure to the ceiling', async () => {
  const snapshot = torrents();
  expect(snapshot.length).toBe(0);
  expect(retryDelayMs()).toBe(1000);
  acceptMessage(JSON.stringify({ timestamp: 1, torrents: [] }));
  // Failures escalate through the failing REST path.
  installFetch({}, []);
  await refreshFromRest();
  expect(retryDelayMs()).toBe(2000);
  await refreshFromRest();
  expect(retryDelayMs()).toBe(4000);
  await refreshFromRest();
  expect(retryDelayMs()).toBe(8000);
  await refreshFromRest();
  expect(retryDelayMs()).toBe(15000);
  expect(backendDown()).toBe(true);
  restore();
});

test('socket handshake records url and handlers', async () => {
  // The socket is an authenticated resource; establish the session first.
  globalThis.fetch = (path) =>
    path.startsWith('/api/auth/status')
      ? {
          ok: true,
          status: 200,
          statusText: 'OK',
          text: async () =>
            JSON.stringify({
              authenticated: true,
              username: 'admin',
              must_change_credentials: false,
            }),
        }
      : { ok: false, status: 503, statusText: 'no mock', text: async () => '' };
  await fetchStatus();
  const opened: string[] = [];
  const fired: string[] = [];
  const handlers = new Map<string, (event: { data?: string }) => void>();
  class Stub {
    constructor(url: string) {
      opened.push(url);
    }
    send(data: string): void {
      void data;
    }
    close(): void {
      fired.push('close');
    }
    addEventListener(type: string, handler: (event: { data?: string }) => void): void {
      handlers.set(type, handler);
    }
  }
  globalThis.WebSocket = Stub as typeof globalThis.WebSocket;
  // The jsdom environment url (http://127.0.0.1:3698/) supplies the origin.
  openSocket();
  expect(opened).toEqual(['ws://127.0.0.1:3698/ws/queue']);
  expect(wsConnected()).toBe(true);
  handlers.get('message')?.({ data: JSON.stringify({ timestamp: 5, torrents: [] }) });
  expect(wsConnected()).toBe(true);
  closeSocket();
  expect(wsConnected()).toBe(false);
  globalThis.WebSocket = realWebSocket;
  globalThis.fetch = realFetch;
});

test('library cache answers locally', async () => {
  const calls: string[] = [];
  installFetch({ '/api/library': {
    movies: [
      { title: 'Heat', imdb_id: 'tt1', year: 2025, path: '/movies/heat.mkv', seeding: true },
      { title: 'Dune', imdb_id: 'tt2', year: 2021, path: '/movies/dune.mkv', seeding: false },
    ],
    shows: [{ title: 'The Last of Us', tmdb_id: 1403, path: '/tv/lou', seasons: [1], seeding: true }],
    sync: {},
  } }, calls);
  await refresh();
  expect(libraryCount()).toBe(3);
  expect(seededTitles()).toBe(2);
  expect(findMovie('tt1')?.title).toBe('Heat');
  expect(localMatches('he', 1).map((item) => item.name)).toEqual(['Heat']);
  // Palette typing must not touch the network.
  expect(localMatches('dun', 5).length).toBe(1);
  expect(calls).toEqual(['/api/library']);
  invalidate();
  expect(isCached()).toBe(false);
  expect(libraryCount()).toBe(0);
  restore();
});

test('music tree caches per folder, clears stale results and ignores a stale reply', async () => {
  let releaseSlow!: (body: unknown) => void;
  const slow = new Promise<unknown>((resolve) => {
    releaseSlow = resolve;
  });
  let slowA = true;
  const calls: string[] = [];
  const treeBody = (folder: string) => ({
    folder,
    breadcrumb: [
      { name: 'Music', path: '' },
      { name: folder, path: folder },
    ],
    folders: [],
    songs: [{ path: `${folder}/01 - Woken.mp3`, title: `Woken ${folder}`, media_type: 'music' }],
  });
  globalThis.fetch = ((path: string) => {
    calls.push(path);
    const folder = new URLSearchParams(path.split('?')[1] ?? '').get('folder') ?? '';
    if (folder === 'A' && slowA) return slow;
    return {
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(treeBody(folder)),
    };
  }) as typeof globalThis.fetch;

  invalidateMusicTree();
  expect(musicTree()).toBe(null);

  const stale = loadMusicTree('A');
  expect(musicTreeLoading()).toBe(true);
  expect(musicTree()).toBe(null);

  // Switching folders clears the old view immediately and loads the new one.
  const fresh = loadMusicTree('B');
  expect(musicTree()).toBe(null);
  expect(musicTreeLoading()).toBe(true);
  await fresh;
  expect(musicTree()?.folder).toBe('B');
  expect(musicTreeLoading()).toBe(false);
  expect(musicTreeError()).toBe(null);
  expect(calls).toEqual(['/api/library/music?folder=A', '/api/library/music?folder=B']);

  // A slower earlier reply must not overwrite the folder now on screen.
  releaseSlow(treeBody('A'));
  await stale;
  expect(musicTree()?.folder).toBe('B');
  expect(calls.length).toBe(2);
  slowA = false;

  // A second read of the same folder is served from its per-folder cache.
  await loadMusicTree('B');
  expect(calls.length).toBe(2);

  // Invalidation drops the cache: the next read goes back to the network.
  invalidateMusicTree();
  expect(musicTree()).toBe(null);
  await loadMusicTree('B');
  expect(musicTree()?.folder).toBe('B');
  expect(calls.at(-1)).toBe('/api/library/music?folder=B');
  expect(calls.length).toBe(3);

  // A failed load reports the error without leaving stale rows behind.
  globalThis.fetch = (() => {
    throw new Error('unmocked path');
  }) as typeof globalThis.fetch;
  await loadMusicTree('C');
  expect(musicTree()).toBe(null);
  expect(musicTreeError()).toContain('backend unreachable');
  expect(musicTreeLoading()).toBe(false);
  restore();
});

test('shell preferences and dialogs', async () => {
  const written: Record<string, string> = {};
  globalThis.localStorage = {
    getItem: (key: string) => written[key],
    setItem: (key: string, value: string) => void (written[key] = value),
  } as typeof globalThis.localStorage;
  setSidebarCollapsed(true);
  expect(sidebarCollapsed()).toBe(true);
  expect(written['onyx.sidebar-collapsed']).toBe('true');
  globalThis.localStorage = undefined as typeof globalThis.localStorage;

  rememberSearch('heat');
  rememberSearch('dune');
  rememberSearch('heat');
  expect(recentSearches()).toEqual(['heat', 'dune']);
  expect(palette()).toEqual({ open: false, query: '' });
  setPalette(true, 'hea');
  expect(palette().query).toBe('hea');

  pushToast({ message: 'queued', kind: 'success', actionLabel: 'Queue', actionPath: '/queue' });
  pushToast({ message: 'offline', kind: 'error' });
  expect(toasts().length).toBe(2);
  clearToasts();
  expect(toasts()).toEqual([]);

  const awaiting = askConfirmation({
    id: 'delete-heat',
    title: 'Delete?',
    message: 'removes 4 files',
    kind: 'danger',
    actionPath: '/library',
  });
  expect(confirmation()?.kind).toBe('danger');
  const answered = answerConfirmation(true);
  expect(answered?.title).toBe('Delete?');
  expect(confirmation()).toBe(null);
  expect(await awaiting).toBe(true);

  openDrawer('movie', { imdb_id: 'tt1' });
  expect(drawer()?.loading).toBe(true);
  expect(drawer()?.releases).toEqual([]);
  setDrawerReleases([{ title: 'x' }], false);
  expect(drawer()?.releases.length).toBe(1);
  closeDrawer();
  expect(drawer()).toBe(null);
});

const chartGenres = [{ id: '0', name: 'All' }, { id: '132', name: 'Pop' }];

function chartBody(kind: string, genre = '0'): Record<string, unknown> {
  if (kind === 'songs') {
    const track = { source: 'deezer', source_id: 'T1', artist: 'Aurora', album: 'Singles', title: 'Woken', duration_ms: 210_000 };
    return { kind, genre, items: [track], tracks: [track], albums: [], playlists: [], genres: chartGenres, errors: {} };
  }
  const card = { source: 'deezer', playlist_id: `${kind}-1`, name: `A ${kind}`, kind: kind === 'albums' ? 'album' : 'playlist', url: 'https://deezer.page/1', tracks: [], complete: true };
  return { kind, genre, items: [card], tracks: [], albums: kind === 'albums' ? [card] : [], playlists: kind === 'playlists' ? [card] : [], genres: chartGenres, errors: {} };
}

function chartResponse(body: unknown, ok = true, status = 200): Record<string, unknown> {
  return { ok, status, statusText: ok ? 'OK' : 'Bad Gateway', text: async () => JSON.stringify(body) };
}

test('chart slots keep independent rows, errors and per-tab retries', async () => {
  const calls: string[] = [];
  let playlistsDown = true;
  globalThis.fetch = ((path: string) => {
    calls.push(path);
    const params = new URLSearchParams(path.split('?')[1] ?? '');
    const kind = params.get('kind') ?? 'songs';
    if (kind === 'playlists' && playlistsDown) {
      return chartResponse({ detail: 'Deezer chart read failed' }, false, 502);
    }
    return chartResponse(chartBody(kind, params.get('genre') ?? '0'));
  }) as typeof globalThis.fetch;

  await refreshMusic();
  expect(chartRows('songs', '0').length).toBe(1);
  expect(chartRows('albums', '0').length).toBe(1);
  expect(chartRows('playlists', '0')).toEqual([]);
  expect(chartError('songs', '0')).toBe(null);
  expect(chartError('playlists', '0')).toContain('HTTP 502');
  expect(genres()[0]).toEqual({ id: '0', name: 'All' });
  expect(genres()[1]).toEqual({ id: '132', name: 'Pop' });

  const before = calls.length;
  playlistsDown = false;
  await retryChart('playlists', '0');
  expect(calls.length - before).toBe(1);
  expect(calls.at(-1)).toBe('/api/music/charts?kind=playlists&genre=0&limit=30');
  expect(chartError('playlists', '0')).toBe(null);
  expect(chartRows('playlists', '0').length).toBe(1);
  expect(chartRows('songs', '0').length).toBe(1);
  expect(activeChart()).toEqual({ kind: 'playlists', genre: '0' });
  restore();
});

test('a filter change clears the old grid and ignores a stale reply', async () => {
  let releaseSongs!: (body: unknown) => void;
  const slowSongs = new Promise<unknown>((resolve) => {
    releaseSongs = resolve;
  });
  const calls: string[] = [];
  globalThis.fetch = ((path: string) => {
    calls.push(path);
    if (path.includes('kind=songs')) return slowSongs;
    return chartResponse(chartBody('albums', '132'));
  }) as typeof globalThis.fetch;

  const stale = loadChart('songs', '0');
  // The new filter starts with an empty grid rather than the old genre's rows.
  expect(chartRows('songs', '0')).toEqual([]);
  await loadChart('albums', '132');
  expect(chartRows('albums', '132').length).toBe(1);
  expect(activeChart()).toEqual({ kind: 'albums', genre: '132' });

  releaseSongs(chartBody('songs', '0'));
  await stale;
  expect(chartRows('songs', '0')).toEqual([]);
  expect(chartRows('albums', '132').length).toBe(1);
  expect(calls).toEqual([
    '/api/music/charts?kind=songs&genre=0&limit=30',
    '/api/music/charts?kind=albums&genre=132&limit=30',
  ]);
  restore();
});
