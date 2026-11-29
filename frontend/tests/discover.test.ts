import { expect, test } from 'vitest';
import { render } from '@testing-library/svelte';
import DiscoverPage from '../src/components/DiscoverPage.svelte';
import TrendingPage from '../src/components/TrendingPage.svelte';
import { currentPath, route, setLocation } from '../src/lib/router.svelte';
import { lastAttempt, payload, retryNow } from '../src/lib/stores/discover.svelte';

declare const globalThis: {
  fetch: (path: string) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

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
  expect(rails.length).toBe(3);
  expect(Array.from(rails).map((rail) => rail.getAttribute('data-rail'))).toEqual([
    'Trending Movies',
    'Trending TV Shows',
    'Trending Anime',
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
