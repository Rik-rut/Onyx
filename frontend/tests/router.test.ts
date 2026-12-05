import { expect, test } from 'vitest';
import { currentPath, navigate, observeHistory, pathFor, resolve, route, setLocation, syncLocation } from '../src/lib/router.svelte';

test('static views resolve from the history path', () => {
  expect(resolve('/', '').view).toBe('discover');
  expect(resolve('/movies', '').view).toBe('movies');
  expect(resolve('/tv/', '').view).toBe('tv');
  expect(resolve('/anime', '').view).toBe('anime');
  expect(resolve('/trending/movies', '').view).toBe('trending');
  expect(resolve('/trending/tv', '').params.category).toBe('tv');
  expect(resolve('/trending/anime', '').params.category).toBe('anime');
  expect(resolve('/trending/invalid', '')).toBe(null);
  expect(resolve('/queue', '').view).toBe('queue');
  expect(resolve('/settings', '').view).toBe('settings');
  // Music is its own destination, and the watch list is separate from it.
  expect(resolve('/music', '').view).toBe('music');
  expect(resolve('/playlists', '').view).toBe('playlists');
});

test('unknown client paths fall through to the shell default', () => {
  expect(resolve('/api/queue', '')).toBe(null);
  expect(resolve('/nope/', '')).toBe(null);
});

test('detail routes extract typed params', () => {
  const movie = resolve('/movie/tt1375666', '');
  expect(movie.view).toBe('movie');
  expect(movie.params.imdbId).toBe('tt1375666');
  const show = resolve('/tv/456', '?q=breaking+bad');
  expect(show.view).toBe('tvshow');
  expect(show.params.showId).toBe('456');
  expect(show.params.q).toBe('breaking bad');
  const anime = resolve('/anime/21', '');
  expect(anime.view).toBe('animedetail');
  expect(anime.params.anilistId).toBe('21');
});

test('query parsing keeps q, genre, sort, kind and tab', () => {
  const matched = resolve('/search', '?q=the%20lake&genre=Comedy&sort=rating&csrf=abc');
  expect(matched.view).toBe('search');
  expect(matched.params).toEqual({ q: 'the lake', genre: 'Comedy', sort: 'rating' });
  // `kind` selects which collection the Library view shows, which is how the
  // My Media Music entry reaches the same route as a distinct destination.
  const collection = resolve('/library', '?kind=music&csrf=abc');
  expect(collection.view).toBe('library');
  expect(collection.params).toEqual({ kind: 'music' });
  // `folder` carries the Music Library drill-down, so a deep link into a
  // collection resolves alongside the Music filter.
  const deepLinked = resolve('/library', '?kind=music&folder=P&csrf=abc');
  expect(deepLinked.view).toBe('library');
  expect(deepLinked.params).toEqual({ kind: 'music', folder: 'P' });
});

test('a music folder deep link round-trips through pathFor', () => {
  const deepLink = '/library?kind=music&folder=P';
  const [bare, query] = deepLink.split('?', 2);
  const matched = resolve(bare, query);
  expect(matched?.view).toBe('library');
  expect(matched?.params.folder).toBe('P');
  expect(pathFor('library', matched?.params ?? {})).toBe(deepLink);
  // Nested folders and spaces survive the encode/decode round trip.
  const nested = resolve('/library', '?kind=music&folder=P%2FSub%20playlist');
  expect(nested?.params.folder).toBe('P/Sub playlist');
  const nestedPath = pathFor('library', nested?.params ?? {});
  const [nestedBare, nestedQuery] = nestedPath.split('?', 2);
  expect(resolve(nestedBare, nestedQuery)?.params.folder).toBe('P/Sub playlist');
});

test('music chart tabs and genre ids survive a deep link', () => {
  const music = resolve('/music', '?tab=playlists&genre=132&csrf=abc');
  expect(music.view).toBe('music');
  expect(music.params).toEqual({ tab: 'playlists', genre: '132' });
  // /music with no tab is the Songs default; the page resolves that itself.
  expect(resolve('/music', '').params).toEqual({});
});

test('pathFor round-trips through resolve', () => {
  for (const [view, params] of [
    ['discover', {}],
    ['trending', { category: 'movies' }],
    ['trending', { category: 'anime' }],
    ['queue', {}],
    ['music', {}],
    ['music', { tab: 'songs', genre: '0' }],
    ['music', { tab: 'playlists', genre: '132' }],
    ['music', { tab: 'albums' }],
    ['playlists', {}],
    ['search', { q: 'the lake' }],
    ['library', { kind: 'music' }],
    ['library', { kind: 'music', folder: 'P/Sub playlist' }],
    ['tv', { genre: 'Drama', sort: 'rating' }],
    ['anime', { genre: 'Fantasy' }],
    ['movie', { imdbId: 'tt1375666' }],
    ['tvshow', { showId: '456' }],
    ['animedetail', { anilistId: '21' }],
  ]) {
    const path = pathFor(view, params);
    const [bare, query] = path.split('?', 2);
    const matched = resolve(bare, query ?? '');
    expect(matched.view).toBe(view);
    for (const [key, value] of Object.entries(params)) {
      expect(matched.params[key]).toBe(value);
    }
  }
});

// The History API surface is injected so the assertions cover the wiring
// (pushState target, popstate handler) rather than a browser engine.
declare const globalThis: {
  window?: {
    location: { pathname: string; search: string };
    history: {
      pushState: (state: Record<string, never>, title: string, target: string) => void;
      replaceState: (url: string, title: string) => void;
    };
    addEventListener: (type: string, handler: (event: { state?: unknown }) => void) => void;
    dispatchEvent: (event: Record<string, unknown>) => boolean;
    scrollTo: (x: number, y: number) => void;
  };
};

const attached = new Map<string, (event: { state?: unknown }) => void>();
const pushed: string[] = [];
const browserLocation = { pathname: '/movies', search: '?genre=Drama' };

function installWindow(): void {
  globalThis.window = {
    location: browserLocation,
    history: {
      pushState: (_state, _title, target) => void pushed.push(target),
      replaceState: (url, _title) => void (browserLocation.pathname = url),
    },
    addEventListener: (type, handler) => void attached.set(type, handler),
    dispatchEvent: () => true,
    scrollTo: () => {},
  };
}

test('navigate pushes the previous route onto history', () => {
  installWindow();
  setLocation('/movie/tt1375666', '');
  expect(route()?.view).toBe('movie');
  navigate('/queue');
  expect(pushed).toEqual(['/queue']);
  expect(currentPath()).toBe('/queue');
  expect(route()?.view).toBe('queue');
});

test('popstate reloads resync the reactive location', () => {
  installWindow();
  observeHistory();
  expect(attached.has('popstate')).toBe(true);
  syncLocation();
  expect(route()?.view).toBe('movies');
  expect(route()?.params.genre).toBe('Drama');
  // A hard reload moves the browser location, then fires popstate on the
  // re-parsed document; the listener republishes it reactively.
  browserLocation.pathname = '/monitored';
  browserLocation.search = '';
  (attached.get('popstate'))?.({});
  expect(route()?.view).toBe('monitored');
});
