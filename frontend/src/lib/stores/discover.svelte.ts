// Reactive Discover feed: lazily fetches /api/discover once, keeps a scheduled
// retry window on failure, and tracks total counts per trending category.
import { api } from '../../lib/api';
import type { DiscoverPayload, MusicTrackRow } from '../../lib/api';

declare const globalThis: {
  setTimeout: (callback: () => void, ms: number) => unknown;
};

// The music fields arrive on the same feed response as the movie/TV/anime
// rails.  Reading them through an optional widening keeps an older payload
// (one without the chart keys) harmless: it simply yields an empty rail.
type MusicDiscover = DiscoverPayload & {
  trending_music?: MusicTrackRow[];
  music_error?: string;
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

// A chart failure travels on a *successful* feed response.  It gets its own
// error/retry counters so the rail can offer its own retry without ever
// flipping the whole Discover page into its retry state.
const music = $state({ error: '', failures: 0, retrying: false });

let pendingAttempt: Promise<DiscoverPayload | null> = Promise.resolve(null);

function initTotals(value: DiscoverPayload): void {
  const counts = value.totals ?? {};
  totals.movies = counts.trending_movies ?? value.trending_movies?.length ?? 0;
  totals.tv = counts.trending_tv ?? value.trending_tv?.length ?? 0;
  totals.anime = counts.trending_anime ?? value.trending_anime?.length ?? 0;
}

function syncMusic(value: DiscoverPayload): void {
  const error = (value as MusicDiscover).music_error ?? '';
  music.error = error;
  music.failures = error ? music.failures + 1 : 0;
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
      syncMusic(value);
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

/** True when the given rail was served from the curated fallback list
 * (live IMDb charts unavailable); older payloads without the flag read false. */
export function railDegraded(category: TrendingCategory): boolean {
  return feed.payload?.degraded?.[category] ?? false;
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

/** Chart tracks from the most recent successful feed, never a separate fetch. */
export function trendingMusic(): MusicTrackRow[] {
  return ((feed.payload ?? {}) as MusicDiscover).trending_music ?? [];
}

export function musicError(): string {
  return music.error;
}

export function musicFailures(): number {
  return music.failures;
}

export function isMusicRetrying(): boolean {
  return music.retrying;
}

/** Refetch the feed for this rail alone; other rails stay rendered meanwhile. */
export async function retryMusic(): Promise<DiscoverPayload | null> {
  if (music.retrying) return pendingAttempt;
  music.retrying = true;
  try {
    return await retryNow();
  } finally {
    music.retrying = false;
  }
}
