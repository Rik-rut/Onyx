import { expect, test } from 'vitest';
import { render } from '@testing-library/svelte';
import MediaRail from '../src/components/MediaRail.svelte';
import DiscoverPage from '../src/components/DiscoverPage.svelte';
import TrendingPage from '../src/components/TrendingPage.svelte';
import { setLocation } from '../src/lib/router.svelte';
import { retryNow } from '../src/lib/stores/discover.svelte';

declare const globalThis: {
  fetch: (path: string, options?: { method?: string; body?: string }) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;
const flush = async () => await null;

const items = [{ title: 'Heat', year: 2025, imdb_id: 'tt222', poster: '', rating: 7.4 }];

const feedBody = (degraded?: Record<string, boolean>) => ({
  spotlight: null,
  trending_movies: items,
  trending_tv: items,
  trending_anime: [],
  top_rated_movies: [],
  totals: {},
  degraded,
  genres: [],
  genres_by_type: {},
  trending_music: [],
  music_error: '',
});

test('MediaRail renders the curated indicator only when degraded', () => {
  const clean = render(MediaRail, {
    props: { title: 'Trending Movies', items, kind: 'movie' },
  });
  expect(clean.container.querySelector('[data-testid="rail-degraded"]')).toBeFalsy();
  clean.unmount();

  const flagged = render(MediaRail, {
    props: { title: 'Trending Movies', items, kind: 'movie', degraded: true },
  });
  const badge = flagged.container.querySelector('[data-testid="rail-degraded"]');
  expect(badge).toBeTruthy();
  expect(badge?.textContent).toContain('Curated');
});

test('DiscoverPage flags only the degraded rail and clears it on a live retry', async () => {
  globalThis.fetch = () => respond(feedBody({ movies: true }));
  setLocation('/', '');
  const view = render(DiscoverPage);
  await retryNow();
  await flush();

  const moviesRail = view.container.querySelector(
    '[data-testid="media-rail"][data-rail="Trending Movies"]',
  ) as HTMLElement;
  const tvRail = view.container.querySelector(
    '[data-testid="media-rail"][data-rail="Trending TV Shows"]',
  ) as HTMLElement;
  expect(moviesRail.querySelector('[data-testid="rail-degraded"]')).toBeTruthy();
  expect(tvRail.querySelector('[data-testid="rail-degraded"]')).toBeFalsy();

  // A later live feed clears the indicator.
  globalThis.fetch = () => respond(feedBody({ movies: false, tv: false }));
  await retryNow();
  await flush();
  expect(
    view.container.querySelector('[data-testid="media-rail"][data-rail="Trending Movies"] [data-testid="rail-degraded"]'),
  ).toBeFalsy();

  globalThis.fetch = realFetch;
});

test('TrendingPage shows the curated indicator from the payload flag', async () => {
  globalThis.fetch = (path: string) => {
    if (path === '/api/discover/trending?category=movies&page=1&limit=20') {
      return respond({
        category: 'movies',
        page: 1,
        total: 1,
        has_more: false,
        items,
        degraded: true,
      });
    }
    throw new Error(`unmocked ${path}`);
  };
  setLocation('/trending/movies', '');
  const view = render(TrendingPage);
  for (let i = 0; i < 12; i += 1) await flush();
  const badge = view.container.querySelector('[data-testid="trending-degraded"]');
  expect(badge).toBeTruthy();
  expect(badge?.textContent).toContain('Curated');

  globalThis.fetch = realFetch;
});

function respond(body: unknown) {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: async () => JSON.stringify(body),
  };
}
