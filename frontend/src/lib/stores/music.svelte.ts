// The music section's discovery state. Each chart tab/genre pair is its own
// slot with its own rows, loading flag and error string, so a failed Deezer
// read darkens only that tab and a retry re-requests only that pair. Search
// results are separate and lead the page whenever a query is active.
import { api, ApiError } from '../../lib/api';
import type {
  MusicChartKind,
  MusicChartPayload,
  MusicGenre,
  MusicPlaylistRow,
  MusicSearchPayload,
  MusicStatusPayload,
  MusicTrackRow,
} from '../../lib/api';

export type MusicTab = MusicChartKind;

export interface MusicChartView {
  kind: MusicTab;
  genre: string;
  rows: Array<MusicTrackRow | MusicPlaylistRow>;
  genres: MusicGenre[];
  loading: boolean;
  error: string | null;
  fetchedAt: number;
}

const chartKey = (kind: MusicTab, genre: string): string => `${kind}:${genre}`;

const box = $state({
  charts: {} as Record<string, MusicChartView>,
  genres: [] as MusicGenre[],
  // The pair the page is currently showing. A reply for a pair the user has
  // since left is stale and is ignored rather than writing an invisible grid.
  active: chartKey('songs', '0'),
  search: [] as MusicTrackRow[],
  searchError: null as string | null,
  searchQuery: '',
  // A pasted link resolves to a playlist, not a text match: the payload names
  // it (mode, identity), and the view renders it at the top of the page with
  // its own actions.
  searchMode: 'search' as 'search' | 'link',
  searchPlaylist: null as MusicPlaylistRow | null,
  status: {} as MusicStatusPayload,
  loaded: false,
  loading: false,
  fetchedAt: 0,
});

// Request generations are deliberately outside the reactive state: they are
// only a guard against a slower earlier reply overwriting a newer one.
const versions: Record<string, number> = {};

function describeFailure(failure: unknown): string {
  if (failure instanceof ApiError) return `${failure.detail} (HTTP ${failure.status})`;
  return String(failure);
}

// The response's `errors` map is kept next to whatever came back: a chart that
// loaded with one site offline says so, rather than pretending all is well.
function railErrors(errors: Record<string, string> | undefined): string | null {
  if (!errors || Object.keys(errors).length === 0) return null;
  return Object.entries(errors)
    .map(([name, detail]) => `${name} offline: ${detail}`)
    .join('; ');
}

function emptyView(kind: MusicTab, genre: string): MusicChartView {
  return { kind, genre, rows: [], genres: [], loading: false, error: null, fetchedAt: 0 };
}

/** Read-only access must never create state: these run inside `$derived`. */
function readSlot(kind: MusicTab, genre: string): MusicChartView {
  return box.charts[chartKey(kind, genre)] ?? emptyView(kind, genre);
}

/** Called before a request starts, outside any derived computation. */
function slot(kind: MusicTab, genre: string): MusicChartView {
  const key = chartKey(kind, genre);
  if (!box.charts[key]) box.charts[key] = emptyView(kind, genre);
  return box.charts[key];
}

export function chartView(kind: MusicTab, genre = '0'): MusicChartView {
  return readSlot(kind, genre);
}

export function chartRows(kind: MusicTab, genre = '0'): Array<MusicTrackRow | MusicPlaylistRow> {
  return readSlot(kind, genre).rows;
}

export function chartLoading(kind: MusicTab, genre = '0'): boolean {
  return readSlot(kind, genre).loading;
}

export function chartError(kind: MusicTab, genre = '0'): string | null {
  return readSlot(kind, genre).error;
}

/** Genre chips from the last successful chart read, All first. */
export function genres(): MusicGenre[] {
  return box.genres.length > 0 ? box.genres : [{ id: '0', name: 'All' }];
}

export function activeChart(): { kind: MusicTab; genre: string } {
  const [kind, genre] = box.active.split(':');
  return { kind: kind as MusicTab, genre };
}

/**
 * Read one chart. `activate` is false only for the compatibility `refresh()`
 * fan-out, where loading the other tabs must not steal the active slot.
 */
export async function loadChart(
  kind: MusicTab,
  genre = '0',
  limit = 30,
  activate = true,
): Promise<void> {
  const key = chartKey(kind, genre);
  if (activate) box.active = key;
  // Remember which pair was current at request time. An inactive warm-up is
  // allowed to finish even though it never owned the active slot.
  const expectedActive = box.active;
  const current = slot(kind, genre);
  const version = (versions[key] = (versions[key] ?? 0) + 1);
  // A filter change shows nothing until its own answer arrives: last genre's
  // grid must never masquerade as this one's.
  current.rows = [];
  current.loading = true;
  current.error = null;
  try {
    const payload: MusicChartPayload = await api.musicCharts(kind, genre, limit);
    if (versions[key] !== version || (activate && box.active !== expectedActive)) return;
    current.rows = Array.isArray(payload.items) ? payload.items : [];
    current.error = railErrors(payload.errors);
    current.fetchedAt = Date.now();
    if (Array.isArray(payload.genres) && payload.genres.length > 0) {
      box.genres = payload.genres;
      current.genres = payload.genres;
    }
  } catch (failure) {
    if (versions[key] !== version || (activate && box.active !== expectedActive)) return;
    current.rows = [];
    current.error = describeFailure(failure);
  } finally {
    if (versions[key] === version) current.loading = false;
  }
}

/** Per-tab retry: re-requests one pair and leaves the other tabs untouched. */
export function retryChart(kind: MusicTab, genre = '0', limit = 30): Promise<void> {
  return loadChart(kind, genre, limit, true);
}

/** Warms all three tabs at a genre without changing the active pair. */
export async function refresh(genre = '0', limit = 30): Promise<void> {
  box.loading = true;
  await Promise.all([
    loadChart('songs', genre, limit, false),
    loadChart('playlists', genre, limit, false),
    loadChart('albums', genre, limit, false),
  ]);
  box.loaded = ['songs', 'playlists', 'albums'].some(
    (kind) => slot(kind as MusicTab, genre).rows.length > 0,
  );
  box.loading = false;
  box.fetchedAt = Date.now();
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

export function searchRows(): MusicTrackRow[] {
  return box.search;
}

export function searchMode(): 'search' | 'link' {
  return box.searchMode;
}

export function searchPlaylist(): MusicPlaylistRow | null {
  return box.searchPlaylist;
}

export function searchError(): string | null {
  return box.searchError;
}

export function searchQuery(): string {
  return box.searchQuery;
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
