// The music section's rails: trending and curated playlists are fetched
// concurrently, each with its own error slot, so one dead source darkens only
// its own rail while the other keeps rendering.  A failed rail is retried on
// its own, which is what the spec's inline retry state asks for.
import { api, ApiError } from '../../lib/api';
import type {
  MusicCuratedPayload,
  MusicPlaylistRow,
  MusicSearchPayload,
  MusicStatusPayload,
  MusicTrackRow,
  MusicTrendingPayload,
} from '../../lib/api';

const box = $state({
  trending: [] as MusicTrackRow[],
  curated: [] as MusicCuratedPayload['playlists'],
  search: [] as MusicSearchPayload['tracks'],
  trendingError: null as string | null,
  curatedError: null as string | null,
  searchError: null as string | null,
  searchQuery: '',
  // A pasted link resolves to a playlist, not a text match: the payload
  // names it (mode, identity), and the view renders it at the top of the
  // page with its own actions.
  searchMode: 'search' as 'search' | 'link',
  searchPlaylist: null as MusicPlaylistRow | null,
  status: {} as MusicStatusPayload,
  loaded: false,
  loading: false,
  fetchedAt: 0,
});

function describeFailure(failure: unknown): string {
  if (failure instanceof ApiError) return `${failure.detail} (HTTP ${failure.status})`;
  return String(failure);
}

// The response's `errors` map is kept next to whatever came back: a rail that
// loaded with one site offline says so, rather than pretending all is well.
function railErrors(errors: Record<string, string> | undefined): string | null {
  if (!errors || Object.keys(errors).length === 0) return null;
  return Object.entries(errors)
    .map(([name, detail]) => `${name} offline: ${detail}`)
    .join('; ');
}

async function loadTrending(): Promise<void> {
  try {
    const payload: MusicTrendingPayload = await api.musicTrending();
    box.trending = payload.tracks;
    box.trendingError = railErrors(payload.errors);
  } catch (failure) {
    box.trending = [];
    box.trendingError = describeFailure(failure);
  }
}

async function loadCurated(): Promise<void> {
  try {
    const payload = await api.musicCurated();
    box.curated = payload.playlists;
    box.curatedError = railErrors(payload.errors);
  } catch (failure) {
    box.curated = [];
    box.curatedError = describeFailure(failure);
  }
}

export async function refresh(): Promise<void> {
  box.loading = true;
  // Both rails are issued before either resolves, so a slow Deezer chart
  // cannot delay the rail that did answer.
  await Promise.all([loadTrending(), loadCurated()]);
  box.loaded = box.trending.length > 0 || box.curated.length > 0;
  box.loading = false;
  box.fetchedAt = Date.now();
}

export function refreshIfStale(maxAgeMs = 30_000): Promise<void> {
  if (box.loaded && Date.now() - box.fetchedAt <= maxAgeMs) return Promise.resolve();
  return refresh();
}

export function retryTrending(): Promise<void> {
  return loadTrending();
}

export function retryCurated(): Promise<void> {
  return loadCurated();
}

export async function runSearch(query: string): Promise<MusicSearchPayload> {
  const trimmed = query.trim();
  box.searchQuery = trimmed;
  if (trimmed === '') {
    box.search = [];
    box.searchError = null;
    box.searchMode = 'search';
    box.searchPlaylist = null;
    return { mode: 'search', tracks: [], albums: [], playlists: [], errors: {} };
  }
  try {
    const payload = await api.musicSearch(trimmed);
    box.search = payload.tracks;
    box.searchError = railErrors(payload.errors);
    box.searchMode = payload.mode;
    box.searchPlaylist = payload.mode === 'link' ? (payload.playlist ?? null) : null;
    return payload;
  } catch (failure) {
    box.search = [];
    box.searchError = describeFailure(failure);
    box.searchMode = 'search';
    box.searchPlaylist = null;
    return { mode: 'search', tracks: [], albums: [], playlists: [], errors: {} };
  }
}

export async function loadStatus(): Promise<MusicStatusPayload> {
  try {
    box.status = await api.musicStatus();
  } catch (failure) {
    box.status = { all: { status: 'offline', detail: describeFailure(failure) } };
  }
  return box.status;
}

export function trending(): MusicTrackRow[] {
  return box.trending;
}

export function curated(): MusicPlaylistRow[] {
  return box.curated;
}

export function searchRows(): MusicTrackRow[] {
  return box.search;
}

export function searchMode(): 'search' | 'link' {
  return box.searchMode;
}

export function searchPlaylist(): MusicPlaylistRow | null {
  return box.searchPlaylist;
}

export function trendingError(): string | null {
  return box.trendingError;
}

export function curatedError(): string | null {
  return box.curatedError;
}

export function searchError(): string | null {
  return box.searchError;
}

export function isLoaded(): boolean {
  return box.loaded;
}

export function isLoading(): boolean {
  return box.loading;
}

export function fetchedAt(): number {
  return box.fetchedAt;
}

export function status(): MusicStatusPayload {
  return box.status;
}
