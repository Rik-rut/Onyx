// Cached disk-library lookup: /library and the Ctrl+K palette both read this
// in-memory copy, so palette typing never hits the network.
import { api, ApiError } from '../../lib/api';
import type { LibraryMovie, LibraryMusic, LibraryShow, MusicLibraryPayload } from '../../lib/api';

interface Cache {
  movies: LibraryMovie[];
  shows: LibraryShow[];
  music: LibraryMusic[];
  syncing: boolean;
  storage: { free_bytes: number; total_bytes: number } | null;
  fetchedAt: number;
}

export interface LocalLibraryMatch {
  name: string;
  kind: 'movie' | 'tv';
  seeding: boolean;
  imdb_id?: string | null;
  tmdb_id?: number | null;
  year?: number | null;
}

const cache = $state({ cached: null as Cache | null });

interface MusicTreeView {
  folder: string;
  payload: MusicLibraryPayload | null;
  loading: boolean;
  error: string | null;
}

// One slot per folder: the folder tree is navigated with Back/Forward, so a
// visited folder's rows are kept and reused instead of re-fetched each time.
const tree = $state({
  slots: {} as Record<string, MusicTreeView>,
  active: '',
});

// Request generations live outside reactive state: they only guard against a
// slower earlier reply overwriting the folder currently on screen.
const treeVersions: Record<string, number> = {};

function treeSlot(folder: string): MusicTreeView {
  if (!tree.slots[folder]) {
    tree.slots[folder] = { folder, payload: null, loading: false, error: null };
  }
  return tree.slots[folder];
}

/** Read-only access must never create state: these run inside `$derived`. */
function activeTree(): MusicTreeView {
  return tree.slots[tree.active] ?? {
    folder: tree.active,
    payload: null,
    loading: false,
    error: null,
  };
}

export function musicTree(): MusicLibraryPayload | null {
  return activeTree().payload;
}

export function musicTreeLoading(): boolean {
  return activeTree().loading;
}

export function musicTreeError(): string | null {
  return activeTree().error;
}

/**
 * Read one folder's tree. A repeat visit is served from the per-folder cache;
 * a new folder clears the visible rows immediately and ignores any slower
 * reply from the folder the person just left.
 */
export async function loadMusicTree(folder = ''): Promise<void> {
  tree.active = folder;
  const cached = tree.slots[folder];
  if (cached?.payload && !cached.loading) return;
  const slot = treeSlot(folder);
  const version = (treeVersions[folder] = (treeVersions[folder] ?? 0) + 1);
  slot.payload = null;
  slot.loading = true;
  slot.error = null;
  try {
    const payload = await api.musicLibrary(folder);
    if (treeVersions[folder] !== version || tree.active !== folder) return;
    slot.payload = payload;
  } catch (failure) {
    if (treeVersions[folder] !== version || tree.active !== folder) return;
    slot.payload = null;
    slot.error =
      failure instanceof ApiError
        ? `${failure.detail} (HTTP ${failure.status})`
        : String(failure);
  } finally {
    if (treeVersions[folder] === version) slot.loading = false;
  }
}

/** Drop every cached folder so the next read goes back to the server. */
export function invalidateMusicTree(): void {
  tree.slots = {};
  for (const key of Object.keys(treeVersions)) delete treeVersions[key];
}

export function isCached(): boolean {
  return cache.cached !== null;
}

export function movies(): LibraryMovie[] {
  return cache.cached?.movies ?? [];
}

export function shows(): LibraryShow[] {
  return cache.cached?.shows ?? [];
}

export function music(): LibraryMusic[] {
  return cache.cached?.music ?? [];
}

export function libraryCount(): number {
  // Titles, deliberately: a downloaded track is counted by its own accessor
  // so the My Media Music badge and the Library badge say different things
  // rather than the same number twice.
  return movies().length + shows().length;
}

export function musicCount(): number {
  return music().length;
}

export function seededTitles(): number {
  return [...movies(), ...shows()].filter((item) => item.seeding).length;
}

export function isSyncing(): boolean {
  return cache.cached?.syncing ?? false;
}

export function storageInfo(): { free_bytes: number; total_bytes: number } | null {
  return cache.cached?.storage ?? null;
}

export async function refresh(rescan = false): Promise<void> {
  const scanned = await api.library(rescan);
  cache.cached = {
    movies: scanned.movies,
    shows: scanned.shows,
    // Optional in the payload: a cached SPA talking to an older backend
    // simply sees no music rows rather than an error.
    music: scanned.music ?? [],
    syncing: Boolean(scanned.syncing),
    storage: scanned.storage ?? null,
    fetchedAt: Date.now(),
  };
}

export async function refreshIfStale(maxAgeMs = 10000): Promise<void> {
  const current = cache.cached;
  if (current && Date.now() - current.fetchedAt <= maxAgeMs) return;
  await refresh();
}

export function invalidate(): void {
  cache.cached = null;
}

export function removeLocalEntry(kind: 'movie' | 'tv', name: string): void {
  const current = cache.cached;
  if (!current) return;
  cache.cached = {
    ...current,
    movies:
      kind === 'movie'
        ? current.movies.filter((item) => item.name !== name)
        : current.movies,
    shows:
      kind === 'tv'
        ? current.shows.filter((item) => item.name !== name)
        : current.shows,
  };
}

export function localMatches(query: string, limit = 8): LocalLibraryMatch[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  const named: LocalLibraryMatch[] = [
    ...movies().map((item) => ({
      name: item.title,
      kind: 'movie' as const,
      seeding: item.seeding,
      imdb_id: item.imdb_id,
      year: item.year,
    })),
    ...shows().map((item) => ({
      name: item.title,
      kind: 'tv' as const,
      seeding: item.seeding,
      tmdb_id: item.tmdb_id,
      year: item.year,
    })),
  ];
  return named.filter((item) => item.name.toLowerCase().includes(needle)).slice(0, limit);
}

export function findMovie(imdbId: string): LibraryMovie | null {
  return movies().find((item) => item.imdb_id === imdbId) ?? null;
}

export function findShow(tmdbId: number): LibraryShow | null {
  return shows().find((item) => item.tmdb_id === tmdbId) ?? null;
}
