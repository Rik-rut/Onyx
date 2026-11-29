// Reactive Discover feed: lazily fetches /api/discover once, keeps a scheduled
// retry window on failure, and tracks total counts per trending category.
import { api } from '../../lib/api';
import type { DiscoverPayload } from '../../lib/api';

declare const globalThis: {
  setTimeout: (callback: () => void, ms: number) => unknown;
};

export type TrendingCategory = 'movies' | 'tv' | 'anime';

export const RETRY_MS = 5000;

const feed = $state({
  payload: null as DiscoverPayload | null,
  failures: 0,
  loading: false,
  retryScheduled: false,
});

const totals = $state<Record<TrendingCategory, number>>({
  movies: 0,
  tv: 0,
  anime: 0,
});

let pendingAttempt: Promise<DiscoverPayload | null> = Promise.resolve(null);

function initTotals(value: DiscoverPayload): void {
  const counts = value.totals ?? {};
  totals.movies = counts.trending_movies ?? value.trending_movies?.length ?? 0;
  totals.tv = counts.trending_tv ?? value.trending_tv?.length ?? 0;
  totals.anime = counts.trending_anime ?? value.trending_anime?.length ?? 0;
}

function attempt(): Promise<DiscoverPayload | null> {
  feed.retryScheduled = false;
  feed.loading = true;
  pendingAttempt = api.discover().then(
    (value) => {
      feed.payload = value;
      feed.failures = 0;
      feed.loading = false;
      initTotals(value);
      return value;
    },
    () => {
      feed.failures += 1;
      feed.loading = false;
      if (!feed.retryScheduled) {
        feed.retryScheduled = true;
        globalThis.setTimeout(() => void attempt(), RETRY_MS);
      }
      return null;
    },
  );
  return pendingAttempt;
}

export function trendingTotal(category: TrendingCategory): number {
  return totals[category];
}

export function lastAttempt(): Promise<DiscoverPayload | null> {
  return pendingAttempt;
}

export function ensureLoaded(): void {
  if (feed.payload || feed.loading || feed.retryScheduled) return;
  attempt();
}

export function retryNow(): Promise<DiscoverPayload | null> {
  return attempt();
}

export function payload(): DiscoverPayload | null {
  return feed.payload;
}

export function isLoading(): boolean {
  return feed.loading && !feed.payload;
}

export function failures(): number {
  return feed.failures;
}

export function errorText(): string {
  if (feed.payload) return '';
  if (feed.failures === 0) return 'Loading the Discover rails…';
  return `Discover unavailable (${feed.failures} attempt${feed.failures === 1 ? '' : 's'}) — retrying in ${RETRY_MS / 1000}s`;
}
