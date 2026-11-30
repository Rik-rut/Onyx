// The music section: two rails fetched at once, each with its own retry state,
// and one search field that also accepts a pasted source link.  Nothing here
// asks for a credential, and a source being offline costs only its own rail.
import { fireEvent, render } from '@testing-library/svelte';
import { expect, test } from 'vitest';
import MusicPage from '../src/components/MusicPage.svelte';
import { currentPath, route, setLocation } from '../src/lib/router.svelte';
import {
  curated,
  curatedError,
  isLoaded,
  loadStatus,
  refresh,
  searchRows,
  status,
  trending,
  trendingError,
} from '../src/lib/stores/music.svelte';
import { clearToasts, toasts } from '../src/lib/stores/ui.svelte';
import { watches as watchedPlaylists, invalidate as invalidateWatchList } from '../src/lib/stores/playlists.svelte';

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

const trendingBody = {
  tracks: [
    {
      source: 'deezer',
      source_id: 'T1',
      artist: 'Aurora',
      album: 'Singles',
      title: 'Woken',
      duration_ms: 210_000,
      cover: 'https://cd.al/woken.jpg',
      order: 1,
      media_type: 'music',
    },
    {
      source: 'spotify',
      source_id: 'T2',
      artist: 'Kanye West',
      album: 'Donda',
      title: 'O Holy Child',
      track_number: 3,
      duration_ms: 154_500,
      cover: '',
      media_type: 'music',
    },
  ],
  // One site answered late: the rail still fills, and the line says who.
  errors: { deezer: 'chart read failed' },
};
const curatedBody = {
  playlists: [
    {
      source: 'spotify',
      playlist_id: 'P1',
      name: 'Today’s Top Hits',
      kind: 'playlist',
      url: SPOTIFY_LINK,
      cover: 'https://i.scdn.co/hits.jpg',
      tracks: [],
      complete: true,
    },
  ],
  errors: {},
};
const searchBody = {
  mode: 'search',
  tracks: [
    {
      source: 'deezer',
      source_id: 'S1',
      artist: 'Duney Soh',
      album: 'Singles',
      title: 'Dune',
      duration_ms: 190_000,
      cover: 'https://cd.al/dune.jpg',
      order: 1,
      media_type: 'music',
    },
  ],
  albums: [],
  playlists: [],
  errors: {},
};
const linkBody = {
  mode: 'link',
  playlist: {
    source: 'spotify',
    playlist_id: '37i9dQZF1DXcBWIGoYBM5M',
    name: 'Today’s Top Hits',
    kind: 'playlist',
    url: SPOTIFY_LINK,
    cover: '',
    complete: true,
    tracks: [
      {
        source: 'spotify',
        source_id: 'L1',
        artist: 'Grimes',
        album: 'Hit Maker',
        title: 'Ascent Of Man',
        track_number: 1,
        duration_ms: 172_000,
        cover: '',
        order: 1,
        media_type: 'music',
      },
    ],
  },
  tracks: [
    {
      source: 'spotify',
      source_id: 'L1',
      artist: 'Grimes',
      album: 'Hit Maker',
      title: 'Ascent Of Man',
      track_number: 1,
      duration_ms: 172_000,
      cover: '',
      order: 1,
      media_type: 'music',
    },
  ],
  albums: [],
  playlists: [],
  errors: {},
};
const statusBody = {
  spotify: { status: 'ok', detail: 'embed reads fine' },
  deezer: { status: 'offline', detail: 'api returned 502' },
};

let calls: string[] = [];
let trendingDown = false;
let trackResult: Record<string, unknown> = {
  status: 'downloaded',
  path: 'downloads/music/Aurora/Singles/01 - Woken.m4a',
};
// A row asked to be heard first: a clip to play, or the reason there is none.
let previewResult: Record<string, unknown> = {
  status: 'ready',
  url: '/api/music/preview/clip/preview-T1.webm',
  seconds: 30,
  source_id: 'T1',
};
// The curated card's Preview action reads the playlist itself.
let peekBody: Record<string, unknown> = {
  playlist: {
    source: 'spotify',
    playlist_id: 'P1',
    name: 'Today’s Top Hits',
    kind: 'playlist',
    url: SPOTIFY_LINK,
    cover: 'https://i.scdn.co/hits.jpg',
    tracks: [],
    complete: true,
  },
  tracks: [
    {
      source: 'spotify',
      source_id: 'P1T1',
      artist: 'Grimes',
      album: 'Hit Maker',
      title: 'Ascent Of Man',
      duration_ms: 172_000,
      cover: 'https://i.scdn.co/ascent.jpg',
      order: 1,
      media_type: 'music',
    },
    {
      source: 'spotify',
      source_id: 'P1T2',
      artist: 'Aurora',
      album: 'Singles',
      title: 'Woken',
      duration_ms: 210_000,
      cover: '',
      order: 2,
      media_type: 'music',
    },
  ],
};

// The watch list a curated card is marked against, and whether adding it
// again comes back as the duplicate it is.
let watchRows: Array<Record<string, unknown>> = [];
let watchConflict = false;

function serve(): void {
  calls = [];
  trendingDown = false;
  trackResult = { status: 'downloaded', path: 'downloads/music/Aurora/Singles/01 - Woken.m4a' };
  previewResult = {
    status: 'ready',
    url: '/api/music/preview/clip/preview-T1.webm',
    seconds: 30,
    source_id: 'T1',
  };
  peekBody = {
    playlist: {
      source: 'spotify',
      playlist_id: 'P1',
      name: 'Today’s Top Hits',
      kind: 'playlist',
      url: SPOTIFY_LINK,
      cover: 'https://i.scdn.co/hits.jpg',
      tracks: [],
      complete: true,
    },
    tracks: [
      {
        source: 'spotify',
        source_id: 'P1T1',
        artist: 'Grimes',
        album: 'Hit Maker',
        title: 'Ascent Of Man',
        duration_ms: 172_000,
        cover: 'https://i.scdn.co/ascent.jpg',
        order: 1,
        media_type: 'music',
      },
      {
        source: 'spotify',
        source_id: 'P1T2',
        artist: 'Aurora',
        album: 'Singles',
        title: 'Woken',
        duration_ms: 210_000,
        cover: '',
        order: 2,
        media_type: 'music',
      },
    ],
  };
  watchRows = [];
  watchConflict = false;
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    calls.push(path);
    const [bare, queryPart = ''] = path.split('?');
    if (bare === '/api/music/trending') {
      if (trendingDown) return offline('Deezer chart read failed', 502);
      return respond(trendingBody);
    }
    if (bare === '/api/music/playlists') return respond(curatedBody);
    if (bare === '/api/music/status') return respond(statusBody);
    if (bare === '/api/music/preview') return respond(previewResult);
    if (bare === '/api/music/playlist') return respond(peekBody);
    if (bare === '/api/music/search') {
      return respond(queryPart.includes('open.spotify.com') ? linkBody : searchBody);
    }
    if (bare === '/api/music/track') return respond(trackResult);
    if (bare === '/api/music/playlist/download') {
      return respond({
        status: 'done',
        playlist: { name: 'Today’s Top Hits', cover: '', url: SPOTIFY_LINK },
        downloaded: 1,
        failed: 0,
        results: [
          { title: 'Ascent Of Man', status: 'downloaded', path: 'music/Grimes/Hit Maker/01 - Ascent Of Man.mp3' },
        ],
      });
    }
    if (bare === '/api/playlists') {
      // A curated card's Watch button posts the link it came from.
      if (String(options?.method ?? 'GET').toUpperCase() === 'POST') {
        if (watchConflict) {
          // The server refuses a second watch and points at the one that exists.
          return {
            ok: false,
            status: 409,
            statusText: 'Conflict',
            text: async () =>
              JSON.stringify({
                detail: "'Today’s Top Hits' is already watched: the existing watch is in the list",
              }),
          };
        }
        return respond({
          status: 'watching',
          watch: {
            id: 7,
            source: 'spotify',
            kind: 'playlist',
            ref: '37i9dQZF1DXcBWIGoYBM5M',
            url: SPOTIFY_LINK,
            name: 'Today’s Top Hits',
            interval_minutes: 1440,
            enabled: 1,
            last_checked_at: null,
            track_count: 50,
            done: 0,
            failed: 0,
            pending: 50,
            playlist_file: '',
          },
        });
      }
      return respond(watchRows);
    }
    throw new Error(`unmocked ${bare}`);
  };
}

const text = (container: HTMLElement, testid: string): string =>
  (container.querySelector(`[data-testid="${testid}"]`)?.textContent ?? '').trim();

test('the trending and curated rails render side by side', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  expect(trending().length).toBe(2);
  expect(curatedError()).toBe(null);
  expect(rendered.container.querySelectorAll('[data-testid="trending-row"]').length).toBe(2);
  expect(rendered.container.querySelectorAll('[data-testid="curated-card"]').length).toBe(1);
  // A track row is typed: duration, title, artist, and a download action.
  expect(text(rendered.container, 'track-duration')).toBe('3:30');
  expect(text(rendered.container, 'track-title')).toBe('Woken');
  expect(text(rendered.container, 'track-artist')).toBe('Aurora · Singles');
  expect(rendered.container.querySelector('[data-testid="music-loading"]')).toBeNull();
  // The partial failure rides along as its own line, without dimming the rail.
  expect(text(rendered.container, 'error-trending-message')).toBe('deezer offline: chart read failed');
  globalThis.fetch = realFetch;
});

test('one dead source darkens only its own rail and retries alone', async () => {
  serve();
  trendingDown = true;
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => trendingError() !== null);

  expect(trending().length).toBe(0);
  // The other rail kept its rows, in the store as well as on screen.
  expect(curated().length).toBe(1);
  // The rail that answered keeps its rows; the failed one shows its own line
  // and a button that re-requests only itself.
  expect(text(rendered.container, 'error-trending-message')).toContain('Deezer chart read failed');
  expect(text(rendered.container, 'error-trending-message')).toContain('HTTP 502');
  expect(rendered.container.querySelector('[data-testid="error-curated"]')).toBeNull();
  expect(rendered.container.querySelectorAll('[data-testid="curated-card"]').length).toBe(1);

  calls = [];
  fireEvent.click(rendered.container.querySelector('[data-testid="retry-trending"]'));
  await settle(() => trending().length === 2);
  expect(calls).toEqual(['/api/music/trending?limit=30']);
  globalThis.fetch = realFetch;
});

test('a pasted playlist link reads through the same search field', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  const field = rendered.container.querySelector('[data-testid="music-query-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  // The binding carries the text; the change event is what submits the search.
  fireEvent.change(field);
  await settle(() => searchRows().length > 0);

  expect(calls.some((path) => path.startsWith('/api/music/search?q='))).toBe(true);
  // The link's own tracks land in the search results, not the trending rail.
  expect(searchRows().map((row) => row.title)).toEqual(['Ascent Of Man']);
  expect(rendered.container.querySelectorAll('[data-testid="music-search-row"]').length).toBe(1);
  expect(text(rendered.container, 'music-search-results')).toContain('Ascent Of Man');
  globalThis.fetch = realFetch;
});

test('a pasted playlist opens at the top of the page, named, with its own actions', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  const field = rendered.container.querySelector('[data-testid="music-query-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  fireEvent.change(field);
  await settle(() => searchRows().length > 0);

  // The opened playlist is named with its own header, above the rails, not a
  // nameless result set someone has to scroll to.
  expect(text(rendered.container, 'opened-playlist-name')).toBe('Today’s Top Hits');
  expect(text(rendered.container, 'opened-playlist-meta')).toContain('Spotify');
  expect(rendered.container.querySelector('[data-testid="opened-playlist-cover-fallback"]')).not.toBeNull();
  expect(rendered.container.querySelector('[data-testid="playlist-download-all"]')).not.toBeNull();
  expect(rendered.container.querySelector('[data-testid="playlist-watch-from-header"]')).not.toBeNull();

  // The results section leads the page: it precedes the trending rail in the DOM.
  const results = rendered.container.querySelector('[data-testid="music-search-results"]');
  const trending = rendered.container.querySelector('[data-testid="trending-rail"]');
  expect(results && trending ? (results.compareDocumentPosition(trending) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0 : false).toBe(true);
  globalThis.fetch = realFetch;
});

test('download all posts the whole playlist and reports the batch', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());
  clearToasts();

  const field = rendered.container.querySelector('[data-testid="music-query-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  fireEvent.change(field);
  await settle(() => searchRows().length > 0);

  calls = [];
  fireEvent.click(rendered.container.querySelector('[data-testid="playlist-download-all"]'));
  await settle(() => calls.some((path) => path.startsWith('/api/music/playlist/download')));

  expect(calls[0]).toBe('/api/music/playlist/download');
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.message).toContain('All 1 tracks of Today’s Top Hits');
  globalThis.fetch = realFetch;
});

test('a failed download explains itself instead of filing nothing', async () => {
  serve();
  trackResult = { status: 'failed', reason: 'no audio within 3s of the expected 3:30' };
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());
  clearToasts();

  fireEvent.click(rendered.container.querySelector('[data-testid="track-download"]'));
  await settle(() => rendered.container.querySelector('[data-testid="music-action-error"]') !== null);

  expect(text(rendered.container, 'music-action-error')).toContain('no audio within 3s');
  expect(toasts().at(-1)?.kind).toBe('error');
  globalThis.fetch = realFetch;
});

test('the playlist watches button opens /playlists', async () => {
  serve();
  await refresh();
  setLocation('/music', '');
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  fireEvent.click(rendered.container.querySelector('[data-testid="music-watches-link"]'));
  await settle(() => route()?.view === 'playlists');
  expect(route()?.view).toBe('playlists');
  expect(currentPath()).toBe('/playlists');
  globalThis.fetch = realFetch;
});

test('the source strip names which sites answered', async () => {
  serve();
  await refresh();
  await loadStatus();
  const rendered = render(MusicPage);
  await settle(() => Object.keys(status()).length > 0);

  const chips = rendered.container.querySelectorAll('[data-testid="source-state"]');
  expect(chips.length).toBe(2);
  expect(chips[0].getAttribute('data-source')).toBe('spotify');
  expect(chips[0].getAttribute('data-state')).toBe('ok');
  expect(chips[1].getAttribute('data-state')).toBe('offline');
  globalThis.fetch = realFetch;
});

test('every row shows artwork, and only a row with none falls back to initials', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  const field = rendered.container.querySelector('[data-testid="music-query-input"]');
  await fireEvent.input(field, { target: { value: 'dune' } });
  fireEvent.change(field);
  // The store still holds the previous test's rows, so wait for this query's
  // answer rather than for "any rows at all".
  await settle(() => searchRows()[0]?.title === 'Dune');

  // The payload carries art for every row now: the list's own cover fills a
  // track that had none, so a rail is not a column of placeholders.
  const covers = rendered.container.querySelectorAll('[data-testid="track-cover"]');
  expect(covers[0].getAttribute('src')).toBe('https://cd.al/woken.jpg');
  const cards = rendered.container.querySelector('[data-testid="playlist-cover"]');
  expect(cards.getAttribute('src')).toBe('https://i.scdn.co/hits.jpg');
  const searchCovers = rendered.container.querySelectorAll('[data-testid="search-cover"]');
  expect(searchCovers[0].getAttribute('src')).toBe('https://cd.al/dune.jpg');

  // Exactly one row's source gave no art at any level, and it keeps the
  // placeholder rather than borrowing someone else's picture.
  const placeholders = rendered.container.querySelectorAll('[data-testid="track-cover-fallback"]');
  expect(placeholders.length).toBe(1);
  expect(placeholders[0].textContent.trim()).toBe('OH');
  globalThis.fetch = realFetch;
});

test('a row can be heard before it is downloaded, and a refusal costs only that row', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  // The point of a preview is answering "is this the version I want" without
  // buying a file, so the row offers playback beside its download action.
  const preview = rendered.container.querySelector('[data-testid="track-preview"]');
  fireEvent.click(preview);
  // The request is pushed synchronously, so waiting on "a call happened" proves
  // nothing; wait for the row to answer with a player.
  await settle(() => rendered.container.querySelector('[data-testid="track-audio"]') !== null);
  expect(calls.filter((path) => path.startsWith('/api/music/preview?')).length).toBe(1);

  const audio = rendered.container.querySelector('[data-testid="track-audio"]');
  expect(audio?.getAttribute('src')).toBe('/api/music/preview/clip/preview-T1.webm');
  expect(audio?.hasAttribute('controls')).toBe(true);
  // Hearing a track claims no file Onyx owns: the download action is untouched.
  expect(rendered.container.querySelector('[data-testid="track-download"]')).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="preview-unavailable"]')).toBeNull();

  // Unavailability is a line on that row, never a failed request: the row
  // stays, keeps its download button, and says why it cannot be heard.
  previewResult = { status: 'unavailable', reason: 'YouTube refused the request as a bot' };
  fireEvent.click(preview);
  await settle(() => text(rendered.container, 'preview-unavailable').includes('bot'));
  expect(rendered.container.querySelector('[data-testid="track-audio"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="track-download"]')).toBeTruthy();
  globalThis.fetch = realFetch;
});

test('the curated Preview action lists the playlist instead of counting it', async () => {
  serve();
  await refresh();
  const rendered = render(MusicPage);
  await settle(() => isLoaded());

  // A track count told nobody which version of a song they were about to get,
  // which is the question a card is actually for.
  fireEvent.click(rendered.container.querySelector('[data-testid="playlist-read"]'));
  await settle(() => rendered.container.querySelectorAll('[data-testid="preview-track"]').length === 2);

  const tracks = rendered.container.querySelectorAll('[data-testid="preview-track"]');
  expect(tracks[0].textContent).toContain('Ascent Of Man');
  expect(tracks[0].textContent).toContain('Grimes');
  expect(tracks[0].textContent).toContain('2:52');
  const covers = rendered.container.querySelectorAll('[data-testid="preview-cover"]');
  expect(covers[0].getAttribute('src')).toBe('https://i.scdn.co/ascent.jpg');
  // A listed track whose source has no art of its own keeps the placeholder
  // rather than showing a broken image.
  expect(rendered.container.querySelector('[data-testid="preview-cover-fallback"]')).toBeTruthy();
  globalThis.fetch = realFetch;
});

test('a watched curated card is marked watched, and pressing Watch again reports the existing watch', async () => {
  serve();
  watchRows = [
    {
      id: 7,
      source: 'spotify',
      kind: 'playlist',
      ref: 'P1',
      url: SPOTIFY_LINK,
      name: 'Today’s Top Hits',
      interval_minutes: 1440,
      enabled: 1,
      last_checked_at: null,
      track_count: 98,
      done: 41,
      failed: 2,
      pending: 55,
      playlist_file: '',
    },
  ];
  await refresh();
  // The watch list is cached across tests in this file, so the page's staleness
  // check would no-op and the badge would read the previous test's watches.
  invalidateWatchList();
  const rendered = render(MusicPage);
  await settle(() => isLoaded() && watchedPlaylists().length === 1);

  // The card that made a watch says so, with the counts the watch has,
  // instead of looking like a playlist nobody has touched.
  const badge = rendered.container.querySelector('[data-testid="watched-badge"]');
  expect(badge?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Watched · 41/98 downloaded');
  expect(badge?.getAttribute('aria-label')).toContain('41 of 98 tracks downloaded');

  // The badge is a route to the watch, which is where its actions live.
  setLocation('/music', '');
  fireEvent.click(badge);
  await settle(() => route()?.view === 'playlists');
  expect(currentPath()).toBe('/playlists');
  setLocation('/music', '');

  // Pressing Watch again on a watched playlist reports the watch it found:
  // the duplicate is a fact about the card, not a failed action.
  watchConflict = true;
  clearToasts();
  fireEvent.click(rendered.container.querySelector('[data-testid="playlist-watch"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('info');
  expect(toasts().at(-1)?.message).toContain('Already watched');
  expect(toasts().at(-1)?.message).toContain('41 of 98');
  globalThis.fetch = realFetch;
});
