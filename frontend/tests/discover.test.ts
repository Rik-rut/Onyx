import { expect, test } from 'vitest';
import { render } from '@testing-library/svelte';
import DiscoverPage from '../src/components/DiscoverPage.svelte';
import TrendingPage from '../src/components/TrendingPage.svelte';
import { currentPath, route, setLocation } from '../src/lib/router.svelte';
import {
  failures,
  lastAttempt,
  musicError,
  payload,
  retryNow,
} from '../src/lib/stores/discover.svelte';

interface FetchCall {
  path: string;
  options?: { method?: string; body?: string };
}

declare const globalThis: {
  fetch: (path: string, options?: { method?: string; body?: string }) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

const respond = (body: unknown) => ({
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify(body),
});

const coverSong = {
  source: 'deezer',
  source_id: 'TRK1',
  artist: 'Artist One',
  album: 'Album One',
  title: 'Song One',
  track_number: 1,
  duration_ms: 181000,
  cover: 'https://art.test/album1.jpg',
  url: 'https://deezer.test/track/1',
  order: 1,
};
const bareSong = {
  source: 'deezer',
  source_id: 'TRK2',
  artist: 'Artist Two',
  album: 'Album Two',
  title: 'Song Two',
  track_number: 2,
  duration_ms: 182000,
  cover: '',
  order: 2,
};

const railsBody = {
  spotlight: { title: 'Dune Part Two', year: 2024, imdb_id: 'tt111', poster: '', rating: 8.2, library_status: 'available' },
  trending_movies: [
    { title: 'Heat', year: 2025, imdb_id: 'tt222', poster: '', rating: 7.4, library_status: null },
    { title: 'Sinners', year: 2024, imdb_id: 'tt333', poster: '', rating: 6.9 },
  ],
  trending_tv: [{ title: 'The Last of Us', tmdb_id: 1403, poster: '', rating: 8.6, library_status: 'monitored' }],
  trending_anime: [{ id: 154587, anilist_id: 154587, title: 'Frieren', year: 2023, poster: '', rating: 9.1 }],
  top_rated_movies: [],
  totals: { trending_movies: 40, trending_tv: 20, trending_anime: 30 },
  genres: [],
  genres_by_type: {},
  trending_music: [coverSong],
  music_error: '',
};

function serve(calls: string[], failing: boolean): void {
  globalThis.fetch = (path: string) => {
    calls.push(path);
    if (failing) throw new Error('scrape failed');
    return {
      ok: true,
      status: 200,
      statusText: 'OK',
      text: async () => JSON.stringify(railsBody),
    };
  };
}

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries = 24): Promise<void> => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    if (done()) return;
    await flush();
  }
};

test('a failed scrape degrades to a retryable panel, then refills on retry with 3 balanced rails', async () => {
  const calls: string[] = [];
  serve(calls, true);
  setLocation('/', '');
  const rendered = render(DiscoverPage);
  await lastAttempt();
  await flush();
  expect(calls).toEqual(['/api/discover']);
  expect(rendered.container.querySelector('[data-testid="discover-error"]')).toBeTruthy();
  expect(rendered.container.querySelector('[data-testid="discover-error-message"]').textContent).toContain(
    'Discover unavailable',
  );

  serve(calls, false);
  await retryNow();
  await flush();
  expect(payload()).toBeTruthy();
  const rails = rendered.container.querySelectorAll('[data-testid="media-rail"]');
  expect(rails.length).toBe(4);
  expect(Array.from(rails).map((rail) => rail.getAttribute('data-rail'))).toEqual([
    'Trending Movies',
    'Trending TV Shows',
    'Trending Anime',
    'Trending Songs',
  ]);
  expect(rendered.container.querySelector('[data-testid="hero-spotlight"]')).toBeTruthy();

  // Badges: rating + library availability render per card.
  const cards = rendered.container.querySelectorAll('[data-testid="poster-card"]');
  expect(cards.length).toBe(5);
  expect(rendered.container.querySelector('[data-testid="rating-badge"]').textContent).toContain('8.2');
  expect(rendered.container.querySelector('[data-testid="availability-badge"]').getAttribute('data-status')).toBe(
    'available',
  );
  expect(rendered.container.querySelector('[data-testid="availability-badge"]').textContent).toBe('In Library');

  // Clicking any card opens its dedicated detail route.
  rendered.container.querySelector('[data-testid="poster-card"][data-id="tt222"]').click();
  await flush();
  expect(currentPath()).toBe('/movie/tt222');
  expect(route()?.view).toBe('movie');

  rendered.container.querySelector('[data-testid="poster-card"][data-kind="tv"]').click();
  await flush();
  expect(currentPath()).toBe('/tv/1403');

  rendered.container.querySelector('[data-testid="poster-card"][data-kind="anime"]')?.click();
  await flush();
  expect(currentPath()).toBe('/anime/154587');
  globalThis.fetch = realFetch;
});

test('View all navigates to /trending/:category and TrendingPage paginates grid results', async () => {
  const calls: string[] = [];
  globalThis.fetch = (path: string) => {
    calls.push(path);
    if (path === '/api/discover') {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(railsBody) };
    }
    if (path === '/api/discover/trending?category=movies&page=1&limit=20') {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () =>
          JSON.stringify({
            category: 'movies',
            page: 1,
            total: 40,
            has_more: true,
            items: [{ title: 'Heat', year: 2025, imdb_id: 'tt222', poster: '', rating: 7.4 }],
          }),
      };
    }
    if (path === '/api/discover/trending?category=movies&page=2&limit=20') {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () =>
          JSON.stringify({
            category: 'movies',
            page: 2,
            total: 40,
            has_more: false,
            items: [{ title: 'Expanded Movie 21', year: 2025, imdb_id: 'tt9999', poster: '', rating: 8.5 }],
          }),
      };
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/', '');
  const discoverView = render(DiscoverPage);
  await retryNow();
  await flush();

  const moviesRail = discoverView.container.querySelector('[data-testid="media-rail"][data-rail="Trending Movies"]') as HTMLElement;
  const viewAll = moviesRail.querySelector('[data-testid="rail-view-all"]') as HTMLElement;
  expect(viewAll.getAttribute('href')).toBe('/trending/movies');
  viewAll.click();
  await flush();
  expect(currentPath()).toBe('/trending/movies');
  expect(route()?.view).toBe('trending');

  const trendingView = render(TrendingPage);
  for (let i = 0; i < 12; i += 1) await flush();
  expect(trendingView.container.querySelector('[data-testid="trending-heading"]')?.textContent).toContain('Trending Movies');
  expect(trendingView.container.querySelector('[data-testid="poster-card"][data-id="tt222"]')).toBeTruthy();

  const loadMore = trendingView.container.querySelector('[data-testid="trending-load-more"]') as HTMLButtonElement;
  expect(loadMore).toBeTruthy();
  loadMore.click();
  for (let i = 0; i < 12; i += 1) await flush();

  expect(calls).toContain('/api/discover/trending?category=movies&page=2&limit=20');
  expect(trendingView.container.querySelector('[data-testid="poster-card"][data-id="tt9999"]')).toBeTruthy();

  globalThis.fetch = realFetch;
});

test('Trending Songs uses each track album art and music actions, never poster navigation', async () => {
  const calls: FetchCall[] = [];
  globalThis.fetch = (path: string, options) => {
    calls.push({ path, options });
    if (path === '/api/discover') {
      return respond({ ...railsBody, trending_music: [coverSong, bareSong], music_error: '' });
    }
    if (path.startsWith('/api/music/preview')) {
      return respond({ status: 'ready', url: '/api/music/preview/clip/preview-test.m4a', seconds: 30 });
    }
    if (path === '/api/music/track') {
      return respond({ status: 'downloaded', path: 'music/Artist One/Album One/01 - Song One.m4a' });
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/', '');
  const view = render(DiscoverPage);
  await retryNow();
  await flush();

  const rail = view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Songs"]') as HTMLElement;
  expect(rail).toBeTruthy();
  const cards = rail.querySelectorAll('[data-testid="music-track-card"]');
  expect(cards.length).toBe(2);
  // Genuine square artwork for the row that has it; initials only for the
  // row that genuinely has none.
  const cover = cards[0].querySelector('[data-testid="track-cover"]') as HTMLImageElement;
  expect(cover).toBeTruthy();
  expect(cover.getAttribute('src')).toBe('https://art.test/album1.jpg');
  expect(cards[0].querySelector('[data-testid="track-cover-fallback"]')).toBeNull();
  const fallback = cards[1].querySelector('[data-testid="track-cover-fallback"]') as HTMLElement;
  expect(fallback).toBeTruthy();
  expect(fallback.textContent).toContain('ST');
  expect(cards[1].querySelector('[data-testid="track-cover"]')).toBeNull();
  expect(cards[0].querySelector('[data-testid="track-title"]').textContent).toContain('Song One');
  expect(cards[0].querySelector('[data-testid="track-artist"]').textContent).toContain('Artist One');

  (cards[0].querySelector('[data-testid="track-preview"]') as HTMLElement).click();
  await settle(() => rail.querySelector('[data-testid="track-audio"]') !== null);
  expect(calls.some((call) => call.path.startsWith('/api/music/preview?'))).toBe(true);
  expect(rail.querySelector('[data-testid="track-audio"]').getAttribute('src')).toBe(
    '/api/music/preview/clip/preview-test.m4a',
  );

  (cards[0].querySelector('[data-testid="track-download"]') as HTMLElement).click();
  await settle(() => calls.some((call) => call.path === '/api/music/track'));
  const download = calls.find((call) => call.path === '/api/music/track');
  expect(download.options.method).toBe('POST');
  expect(download.options.body).toContain('TRK1');
  expect(download.options.body).toContain('Song One');

  // Music actions never navigate to a movie/TV detail page.
  expect(currentPath()).toBe('/');
  expect(route()?.view).toBe('discover');
  globalThis.fetch = realFetch;
});

test('songs view-all opens Music with the Songs tab, and no playlist/album rails are added', async () => {
  globalThis.fetch = (path: string) => {
    if (path === '/api/discover') return respond({ ...railsBody, trending_music: [coverSong], music_error: '' });
    throw new Error(`unmocked ${path}`);
  };
  setLocation('/', '');
  const view = render(DiscoverPage);
  await retryNow();
  await flush();

  expect(
    Array.from(view.container.querySelectorAll('[data-testid="media-rail"]')).map((rail) =>
      rail.getAttribute('data-rail'),
    ),
  ).toEqual(['Trending Movies', 'Trending TV Shows', 'Trending Anime', 'Trending Songs']);

  const rail = view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Songs"]') as HTMLElement;
  const viewAll = rail.querySelector('[data-testid="music-view-all"]') as HTMLAnchorElement;
  expect(viewAll.getAttribute('href')).toBe('/music?tab=songs');
  viewAll.click();
  await flush();
  expect(currentPath()).toBe('/music');
  expect(route()?.view).toBe('music');
  expect(route()?.params.tab).toBe('songs');
  globalThis.fetch = realFetch;
});

test('a chart failure retries inside its own rail without entering the whole-page retry state', async () => {
  let chartDown = true;
  globalThis.fetch = (path: string) => {
    if (path === '/api/discover') {
      return respond(
        chartDown
          ? { ...railsBody, trending_music: [], music_error: 'deezer: chart read failed' }
          : { ...railsBody, trending_music: [coverSong], music_error: '' },
      );
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/', '');
  const view = render(DiscoverPage);
  await retryNow();
  await flush();

  expect(view.container.querySelector('[data-testid="discover-error"]')).toBeNull();
  expect(view.container.querySelector('[data-testid="discover-retry"]')).toBeNull();
  expect(failures()).toBe(0);
  expect(view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Movies"]')).toBeTruthy();
  expect(view.container.querySelector('[data-testid="media-rail"][data-rail="Trending TV Shows"]')).toBeTruthy();
  expect(view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Anime"]')).toBeTruthy();

  const rail = view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Songs"]') as HTMLElement;
  expect(rail.querySelector('[data-testid="music-rail-error-message"]').textContent).toBe(
    'deezer: chart read failed',
  );
  expect(musicError()).toBe('deezer: chart read failed');

  chartDown = false;
  (rail.querySelector('[data-testid="music-retry"]') as HTMLElement).click();
  await settle(() => musicError() === '' && rail.querySelector('[data-testid="track-cover"]') !== null);
  expect(musicError()).toBe('');
  expect(rail.querySelector('[data-testid="music-rail-error"]')).toBeNull();
  expect(rail.querySelector('[data-testid="track-cover"]').getAttribute('src')).toBe(
    'https://art.test/album1.jpg',
  );
  expect(view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Movies"]')).toBeTruthy();
  globalThis.fetch = realFetch;
});
