// /search?q= results store: the movie, TV and music sources fetch concurrently
// (Promise.all over per-source withResolvers guards), so a dead indexer only
// darkens its own panel; retry() targets just the failed sources.
import { api, ApiError, musicSearchRows } from '../../lib/api';
import type { MediaItem, MusicSearchPayload, MusicSearchRow } from '../../lib/api';
import { rememberSearch } from '../../lib/stores/ui.svelte';

type Source = 'movies' | 'tv' | 'music';

interface SourceResult {
  items: unknown[];
  error: string | null;
}

const box = $state({
  query: '',
  movies: [] as MediaItem[],
  tv: [] as MediaItem[],
  music: [] as MusicSearchRow[],
  moviesError: null as string | null,
  tvError: null as string | null,
  musicError: null as string | null,
  // A pasted source link opens a track list rather than matching text; the
  // tab has to name what it opened, or 98 rows look like a random result set.
  opened: null as { name: string; url: string } | null,
  musicRaw: null as MusicSearchPayload | null,
});

const searchSources: Array<Source> = ['movies', 'tv', 'music'];

// Each fetcher returns that tab's rows; music flattens its buckets into typed
// rows so a song can never be mistaken for a film poster in the grid below.
const fetchers: Record<Source, (query: string) => Promise<unknown[]>> = {
  movies: (query) => api.searchMovies(query),
  tv: (query) => api.searchTv(query),
  music: (query) =>
    api.searchMusic(query).then((payload) => {
      box.musicRaw = payload;
      // Link mode means the tab followed a paste: keep the list it opened so
      // the view can label its rows, and clear it for a plain text query.
      box.opened =
        payload.mode === 'link' && payload.playlist
          ? { name: payload.playlist.name, url: payload.playlist.url ?? '' }
          : null;
      return musicSearchRows(payload);
    }),
};

// Plain module var on the perform guard: the page effect calls perform() on
// every re-run, and $state read here would be tracked into that same effect.
let attemptedQuery: string | null = null;

function describeFailure(failure: unknown): string {
  if (failure instanceof ApiError) return `${failure.detail} (HTTP ${failure.status})`;
  return String(failure);
}

// Bridge one source through a resolver guard: its rejection becomes a
// per-source result, so Promise.all over the trio never aborts on one side.
function guarded(fetcher: () => Promise<unknown[]>): Promise<SourceResult> {
  const { promise, resolve, reject } = Promise.withResolvers<unknown[]>();
  fetcher().then((items) => resolve(items), (failure) => reject(failure));
  return promise
    .then((items) => ({ items, error: null }) as SourceResult)
    .catch((failure) => ({ items: [] as unknown[], error: describeFailure(failure) } as SourceResult));
}

// All three fetchers are invoked synchronously here, so every request is issued
// before any response resolves — the parallelism tests assert.
let pendingAttempt: Promise<void> = Promise.resolve();

function runSearch(sources: Array<Source>, query: string): Promise<void> {
  pendingAttempt = Promise.all(
    sources.map((source) => guarded(() => fetchers[source](query))),
  ).then(
    (results) => {
      for (let index = 0; index < sources.length; index += 1) {
        const result = results[index];
        if (sources[index] === 'movies') {
          box.movies = result.items as MediaItem[];
          box.moviesError = result.error;
        } else if (sources[index] === 'tv') {
          box.tv = result.items as MediaItem[];
          box.tvError = result.error;
        } else {
          box.music = result.items as MusicSearchRow[];
          box.musicError = result.error;
        }
      }
    },
  );
  return pendingAttempt;
}

function failedSources(): Array<Source> {
  const failed: Array<Source> = [];
  if (box.moviesError !== null) failed.push('movies');
  if (box.tvError !== null) failed.push('tv');
  if (box.musicError !== null) failed.push('music');
  return failed;
}

export function perform(query: string): Promise<void> {
  const trimmed = query.trim();
  // Same query already attempted: keep the current results (a page effect
  // re-runs this on every store write, so the guard must short-circuit).
  if (trimmed !== '' && trimmed === attemptedQuery) return pendingAttempt;
  attemptedQuery = trimmed;
  box.query = trimmed;
  box.movies = [];
  box.tv = [];
  box.music = [];
  box.moviesError = null;
  box.tvError = null;
  box.musicError = null;
  box.opened = null;
  box.musicRaw = null;
  rememberSearch(trimmed);
  return runSearch(searchSources, trimmed);
}

// Re-request only the sources that failed on the last attempt.
export function retry(): Promise<void> {
  const failed = failedSources();
  if (failed.length === 0) return pendingAttempt;
  return runSearch(failed, box.query);
}

export function retryMovies(): Promise<void> {
  return runSearch(['movies'], box.query);
}

export function retryTv(): Promise<void> {
  return runSearch(['tv'], box.query);
}

export function retryMusic(): Promise<void> {
  return runSearch(['music'], box.query);
}

// The in-flight attempt resolves once every guarded source has written its
// slice; callers/tests await it instead of guessing microtask hops.
export function lastAttempt(): Promise<void> {
  return pendingAttempt;
}

export function queryText(): string {
  return box.query;
}

export function movies(): MediaItem[] {
  return box.movies;
}

export function tv(): MediaItem[] {
  return box.tv;
}

export function music(): MusicSearchRow[] {
  return box.music;
}

export function opened(): { name: string; url: string } | null {
  return box.opened;
}

export function musicPayload(): MusicSearchPayload | null {
  return box.musicRaw;
}

export function errors(): { movies: string | null; tv: string | null; music: string | null } {
  return { movies: box.moviesError, tv: box.tvError, music: box.musicError };
}
