// Typed REST client for Onyx's FastAPI surface (src/arr/web/routes/*.py).
// Relative paths keep the SPA same-origin: production is served by FastAPI
// itself, development by scripts/dev-proxy.mjs.
import { navigate } from './router.svelte';
import { markUnauthenticated } from './stores/auth.svelte';
interface Fetched {
  ok: boolean;
  status: number;
  statusText: string;
  text: () => Promise<string>;
}

interface FetchOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: string;
}

declare const globalThis: {
  fetch: (url: string, options?: FetchOptions) => Promise<Fetched>;
};

const BASE = '/api';
export const queueSocketUrl = '/ws/queue';

export const MOVIE_GENRES: readonly string[] = [
  'Action',
  'Adventure',
  'Animation',
  'Comedy',
  'Crime',
  'Drama',
  'Fantasy',
  'Horror',
  'Mystery',
  'Romance',
  'Sci-Fi',
  'Thriller',
];

export const TV_GENRES: readonly string[] = [
  'Action',
  'Adventure',
  'Animation',
  'Anime',
  'Comedy',
  'Crime',
  'Drama',
  'Fantasy',
  'Horror',
  'Mystery',
  'Romance',
  'Sci-Fi',
  'Thriller',
];

export const ANIME_GENRES: readonly string[] = [
  'Action',
  'Adventure',
  'Comedy',
  'Drama',
  'Fantasy',
  'Horror',
  'Mecha',
  'Mystery',
  'Psychological',
  'Romance',
  'Sci-Fi',
  'Slice of Life',
  'Sports',
  'Supernatural',
  'Thriller',
];

export const BROWSE_SORTS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'popular', label: 'Popular' },
  { value: 'rating', label: 'Top Rated' },
  { value: 'newest', label: 'Newest' },
];

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly path: string;

  constructor(status: number, detail: string, path: string) {
    super(detail);
    this.status = status;
    this.detail = detail;
    this.path = path;
  }
}

export const isDuplicateDownload = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 409;

function buildQuery(values: Record<string, unknown>): string {
  const parts: string[] = [];
  for (const [key, value] of Object.entries(values)) {
    if (value === undefined || value === null || value === '') continue;
    parts.push(`${key}=${encodeURIComponent(String(value))}`);
  }
  return parts.length ? `?${parts.join('&')}` : '';
}

export async function request(method: string, path: string, body?: unknown): Promise<unknown> {
  const options: FetchOptions = { method };
  if (body !== undefined) {
    options.headers = { 'content-type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  let response: Fetched;
  try {
    response = await globalThis.fetch(path, options);
  } catch (failure) {
    throw new ApiError(0, `backend unreachable: ${String(failure)}`, path);
  }
  const payload = await response.text();
  if (response.ok) return payload === '' ? null : JSON.parse(payload);
  let detail = response.statusText;
  try {
    const parsed = JSON.parse(payload);
    if (parsed && typeof parsed.detail === 'string') detail = parsed.detail;
  } catch (parseFailure) {
    void parseFailure;
  }
  // A 401 from the session gate means the session is gone: back to /login.
  if (response.status === 401 && !path.startsWith('/api/auth/login')) {
    navigate('/login');
    markUnauthenticated();
  }
  throw new ApiError(response.status, detail, path);
}

export interface MediaItem {
  id?: string | number;
  imdb_id?: string;
  tmdb_id?: number;
  anilist_id?: number;
  title?: string;
  romaji_title?: string | null;
  name?: string;
  year?: number | null;
  rating?: number | string | null;
  format?: string;
  episodes?: number | null;
  genres?: string[];
  poster?: string;
  banner?: string;
  overview?: string;
  media_type?: 'movie' | 'tv';
  in_library?: boolean;
  library_status?: 'available' | 'partial' | 'monitored' | 'queued' | null;
  available_seasons?: Record<string, number[]>;
  monitored?: boolean;
}

export interface DiscoverPayload {
  spotlight: MediaItem | null;
  trending_movies: MediaItem[];
  trending_tv: MediaItem[];
  trending_anime?: MediaItem[];
  top_rated_movies: MediaItem[];
  /** The global songs chart, gathered separately from the movie/TV feeds. */
  trending_music: MusicTrackRow[];
  /** A chart failure is isolated here; it never suppresses the other rails. */
  music_error: string;
  totals?: Record<string, number>;
  /** Per-rail flags: true when that rail is served from the curated fallback
   * list because the live IMDb charts were unreachable. Older payloads may
   * omit it; readers treat a missing flag as "not degraded". */
  degraded?: Partial<Record<'movies' | 'tv' | 'anime', boolean>>;
  genres: string[];
  genres_by_type: Record<string, string[]>;
}

export interface TrendingPayload {
  category: 'movies' | 'tv' | 'anime' | 'top_rated';
  page: number;
  total: number;
  has_more: boolean;
  items: MediaItem[];
  /** True when this page is served from the curated fallback list. */
  degraded?: boolean;
}

export interface BrowsePayload {
  media_type: 'movie' | 'tv' | 'anime';
  genre: string;
  sort?: string;
  page: number;
  has_more: boolean;
  items: MediaItem[];
}

export interface ReleaseItem {
  indexer: string;
  title: string;
  infohash: string;
  magnet: string;
  seeds: number;
  peers: number;
  size_bytes: number;
  resolution?: string | null;
  codec?: string | null;
  source?: string | null;
  score: number;
  is_pack: boolean;
  /** Original indexer torrent name, kept for the drawer's coverage display. */
  raw_title?: string | null;
  /** Parsed season number, when the release names one. */
  season?: number | null;
  /** Parsed episode number, when the release names one. */
  episode?: number | null;
  /** Seasons covered by a pack (list-typed season from the release name). */
  seasons?: number[] | null;
  /** Pre-computed coverage label: "S02", "S02E05", or a range like "S01-S05". */
  season_label?: string | null;
  reasons?: string[];
}

export interface QueueItem {
  id: number | string;
  infohash: string;
  name: string;
  progress: number;
  status_code: number;
  status: string;
  rate_download: number;
  rate_upload: number;
  eta: number;
  total_size: number;
  media_type?: string | null;
  group_title?: string | null;
  group_key?: string | null;
  year?: number | null;
  season?: number | null;
  episode?: number | null;
  imdb_id?: string | null;
  tmdb_id?: number | null;
  created_at?: number | null;
  seeds?: number | null;
  uploaded?: number | null;
}

export interface MusicQueueRow {
  /** One track's place in the Queue view's music group.

   * A separate type, not a `QueueItem` with holes in it: a track has no
   * infohash, no daemon id and no transfer rate, so none of the torrent
   * controls can be honored on it.
   */
  key: string;
  match_key?: string;
  /** Null for an in-memory single-track job: it belongs to no collection. */
  watch_id: number | null;
  watch_name: string;
  state: string;
  title: string;
  artist: string;
  album: string;
  track_number: number | null;
  position: number;
  destination: string;
  reason: string;
  media_type: 'music';
  // Display fields for the grouped Queue view.  Optional so an older server's
  // rows still type-check; the view falls back cleanly when they are absent.
  cover?: string;
  folder?: string;
  kind?: string;
  manual_only?: boolean;
  updated_at?: number;
  /** True for single-track jobs, which group under "Single tracks". */
  single?: boolean;
  source?: string;
  source_id?: string;
  duration_ms?: number;
}

export interface MusicQueueCollection {
  /** One collection's exact counts, so a capped row list still shows true progress. */
  watch_id: number;
  name: string;
  cover?: string;
  /** The library folder under /library?kind=music this collection files into. */
  folder?: string;
  kind?: string;
  manual_only?: boolean;
  done: number;
  failed: number;
  in_flight: number;
  total: number;
}

export interface MusicQueuePayload {
  /** The group's rows, capped; the two counts carry what exists overall. */
  tracks: MusicQueueRow[];
  /** Per-collection summaries; optional for an older server's payload. */
  collections?: MusicQueueCollection[];
  total: number;
  in_flight: number;
}

export interface LibraryMovie {
  name: string;
  title: string;
  year: number | null;
  path: string;
  file_count: number;
  size_mb: number;
  primary_ext: string;
  imdb_id: string | null;
  seeding: boolean;
  poster: string;
}

export interface LibraryShow {
  name: string;
  title: string;
  year: number | null;
  path: string;
  seasons_count: number;
  episodes_count: number;
  monitored_count: number;
  missing: number[];
  monitored: boolean;
  monitored_id: number | null;
  tmdb_id: number | null;
  seeding: boolean;
  poster: string;
}

export interface LibraryMusic {
  /** One track the music path filed, listed beside movies and shows.
   *
   * The identity a person scans for is artist, album and the position the
   * track holds in the list it came from, so those are required here; the
   * artwork is the watch's own, which is why it is optional.
   */
  name: string;
  title: string;
  artist: string;
  album: string;
  track_number: number;
  year: number | null;
  path: string;
  file_count: number;
  size_mb: number;
  primary_ext: string;
  media_type: 'music';
  seeding: boolean;
  poster: string;
  cover?: string;
  watch_id: number;
  watch_name: string;
  source: string;
  source_id: string;
  duration_ms?: number;
  /** Epoch seconds: the watch-track created_at, or file mtime for a loose
   * file. Optional so a cached SPA reading an older backend shows no date. */
  added_at?: number | null;
}

export interface LibraryPayload {
  movies: LibraryMovie[];
  shows: LibraryShow[];
  /** Downloaded tracks: watch-filed ones from the watch tables, one-shot
   * downloads from the music folder itself. Optional so a view reading an
   * older payload still works; the store falls back to no rows. */
  music?: LibraryMusic[];
  sync: Record<string, unknown>;
  syncing?: boolean;
  storage?: { free_bytes: number; total_bytes: number };
}

/** One group tile in the folder-first Music Library. `kind` is the watch's
 * kind when the folder is a collection, or `folder` for a plain directory. */
export interface MusicLibraryFolder {
  name: string;
  path: string;
  cover: string;
  song_count: number;
  kind: string;
  /** The collection that owns this folder; 0 for a plain directory. */
  watch_id?: number;
}

/** A single folder's contents from GET /api/library/music, breadcrumb first. */
export interface MusicLibraryPayload {
  folder: string;
  breadcrumb: Array<{ name: string; path: string }>;
  folders: MusicLibraryFolder[];
  songs: LibraryMusic[];
}

/** Shared, recoverable result from a song or collection deletion. */
export interface MusicDeletionPayload {
  deleted: boolean;
  trashed: string[];
  kept_shared: string[];
  left_on_disk: string[];
  reason: string;
}

export interface AnimeDetails {
  id: number;
  anilist_id: number;
  title: string;
  romaji_title: string | null;
  native_title: string | null;
  year: number | null;
  rating: number | null;
  format: string;
  status: string;
  episodes: number | null;
  duration: number | null;
  genres: string[];
  poster: string;
  banner: string;
  studios: string[];
  overview: string;
  media_type: 'movie' | 'tv';
  episodes_list: Array<{
    episode_number: number;
    name: string;
    air_date: string | null;
    available: boolean;
  }>;
  episodes_count: number;
  in_library: boolean;
  library_status: 'available' | 'partial' | 'monitored' | 'queued' | null;
  monitored: boolean;
  available_seasons: Record<string, number[]>;
  similar: MediaItem[];
}

export interface SeriesRow {
  id: number;
  tmdb_id: number;
  imdb_id: string | null;
  title: string;
  status: string | null;
  quality: string | null;
  total_episodes: number;
  imported_episodes: number;
  missing_episodes: number;
}

export interface MovieDetails {
  id: string;
  imdb_id: string;
  title: string;
  year: number | null;
  overview: string;
  rating: number | null;
  genres: string[];
  runtime: number | null;
  poster: string;
  stars: string[];
  similar: MediaItem[];
  degraded: boolean;
  in_library: boolean;
  library_status: 'available' | 'partial' | 'monitored' | 'queued' | null;
}

export interface TvDetails {
  id: number;
  title: string;
  year: number | null;
  imdb_id: string | null;
  tvdb_id: string | null;
  status: string | null;
  seasons: Array<{ season_number: number; episodes: Array<Record<string, unknown>> }>;
  in_library: boolean;
  library_status: 'available' | 'partial' | 'monitored' | 'queued' | null;
  monitored: boolean;
  available_seasons: Record<string, number[]>;
  overview: string;
  rating: number | null;
  genres: string[];
  poster: string;
  network: string;
  similar: MediaItem[];
}

export interface MusicTrackRow {
  source: string;
  source_id: string;
  artist: string;
  album: string;
  title: string;
  track_number?: number | null;
  duration_ms: number;
  cover?: string;
  url?: string;
  order?: number;
  media_type?: 'music';
  /** The row's own album id, forwarded on downloads so the file keeps its
   * catalogue identity alongside the cover. */
  album_id?: string;
}

export interface MusicPlaylistRow {
  source: string;
  playlist_id: string;
  name: string;
  cover?: string;
  url?: string;
  kind: 'playlist' | 'album' | 'artist' | 'track';
  tracks: MusicTrackRow[];
  complete?: boolean;
  /** The track count the source reports (a card's nb_tracks) or a full
   * read's length; 0/absent means the source reported nothing. */
  track_count?: number;
}

export interface MusicTrendingPayload {
  tracks: MusicTrackRow[];
  errors: Record<string, string>;
}

export interface MusicCuratedPayload {
  playlists: MusicPlaylistRow[];
  errors: Record<string, string>;
}

export type MusicChartKind = 'songs' | 'playlists' | 'albums';

/** One genre choice from the chart endpoint; `0` is the unfiltered chart. */
export interface MusicGenre {
  id: string;
  name: string;
}

/** A single chart read. `items` is the active bucket for `kind`, so a tab can
 * render it without guessing whether the rows are tracks or collections. */
export interface MusicChartPayload {
  kind: MusicChartKind;
  genre: string;
  items: Array<MusicTrackRow | MusicPlaylistRow>;
  tracks: MusicTrackRow[];
  albums: MusicPlaylistRow[];
  playlists: MusicPlaylistRow[];
  genres: MusicGenre[];
  errors: Record<string, string>;
}

export interface MusicRepairResult {
  title: string;
  status: 'repaired' | 'skipped' | 'failed';
  reason: string;
}

export interface MusicRepairPayload {
  repaired: number;
  skipped: number;
  failed: number;
  results: MusicRepairResult[];
}

export interface MusicSearchPayload {
  mode: 'search' | 'link';
  tracks: MusicTrackRow[];
  albums: MusicPlaylistRow[];
  playlists: MusicPlaylistRow[];
  playlist?: MusicPlaylistRow;
  errors: Record<string, string>;
}

export type MusicStatusPayload = Record<string, { status: string; detail: string }>;

export interface MusicSearchRow {
  /** Flattened, typed row for the Music tab of /search?q=. */
  kind: 'track' | 'album' | 'playlist';
  title: string;
  artist?: string;
  album?: string;
  duration_ms?: number;
  cover?: string;
  source: string;
  media_type: 'music';
  /** The row's own identity, so a download names the recording it listed
   * rather than asking the source to guess from the title. */
  source_id?: string;
  track_number?: number | null;
}

export function musicSearchRows(payload: MusicSearchPayload): MusicSearchRow[] {
  // Tracks first, then the cards: the tab is one list, but each row keeps the
  // kind it came from so the row can offer the right action.
  const rows: MusicSearchRow[] = [];
  for (const track of payload.tracks ?? []) {
    rows.push({
      kind: 'track',
      title: track.title,
      artist: track.artist,
      album: track.album,
      duration_ms: track.duration_ms,
      cover: track.cover,
      source: track.source,
      media_type: 'music',
      source_id: track.source_id,
      track_number: track.track_number,
    });
  }
  for (const [kind, cards] of [['album', payload.albums ?? []], ['playlist', payload.playlists ?? []]] as const) {
    for (const card of cards) {
      rows.push({ kind, title: card.name, cover: card.cover, source: card.source, media_type: 'music' });
    }
  }
  return rows;
}

export interface PlaylistWatchRow {
  id: number;
  source: string;
  kind: string;
  ref: string;
  url: string;
  name: string;
  cover?: string;
  /** The library folder (relative to the music root) this collection files into. */
  folder?: string;
  interval_minutes: number;
  enabled: number;
  last_checked_at?: number | null;
  track_count: number;
  done: number;
  failed: number;
  pending: number;
  playlist_file: string;
}

export interface PlaylistSweepPayload {
  status?: string;
  watch: PlaylistWatchRow;
  sweep?: {
    watch_id: number;
    name: string;
    checked_at: number;
    downloaded: string[];
    reused: string[];
    failed: Array<{ title: string; reason: string }>;
    pruned: string[];
    complete: boolean;
    error: string;
    backfill: boolean;
  };
}

export interface MusicPreviewPayload {
  /** A row heard before it is bought: a clip to play, or why there is none. */
  status: 'ready' | 'unavailable';
  url?: string;
  seconds?: number;
  reason?: string;
  source_id?: string;
}

export interface MusicTrackResult {
  status: 'downloaded' | 'failed';
  path?: string;
  reason?: string;
  duration_ms?: number;
  source_id?: string;
}

export interface MusicPlaylistDownloadRow {
  title: string;
  status: 'downloaded' | 'failed';
  path?: string;
  reason?: string;
}

export interface MusicPlaylistDownloadPayload {
  status: 'started' | 'done';
  playlist: { name: string; cover?: string; url?: string };
  downloaded?: number;
  failed?: number;
  results?: MusicPlaylistDownloadRow[];
  watch_id?: number;
}

export interface ConfigValues {
  download_root: string;
  library_root: string;
  import_mode: string;
  max_concurrent_downloads: number;
  prefer_season_packs: boolean;
  seeding_policy: string;
  resolutions: string[];
  subtitle_languages: string[];
  subtitles_enabled: boolean;
  subtitles_forced_only: boolean;
  max_download_speed_kbps: number | null;
  max_upload_speed_kbps: number | null;
  // The Music section of Settings.  Optional in the type so an older saved
  // config (or a test literal) still type-checks; the server defaults them.
  music_format?: string;
  music_trash_days?: number;
  music_write_m3u?: boolean;
  /** A cookies file *path* for YouTube sign-in recovery - never a secret here. */
  cookies_file?: string;
}

export type DownloadProfileResolution = 'any' | '2160p' | '1080p' | '720p';
export type DownloadProfileStrategy = 'score' | 'seeds' | 'size';

export interface DownloadAllSeasonSpec {
  season_number: number;
  episodes: number[];
}

export interface DownloadAllPayload {
  title: string;
  alt_title?: string;
  tmdb_id?: number;
  imdb_id?: string | null;
  year?: number | null;
  anime?: boolean;
  seasons: DownloadAllSeasonSpec[];
  resolution: DownloadProfileResolution;
  strategy: DownloadProfileStrategy;
  prefer_packs: boolean;
}

export interface DownloadAllResult {
  status: string;
  queued: Array<Record<string, unknown>>;
  queued_count: number;
  skipped_existing: number;
  not_found: Array<{ season: number; episode: number | null }>;
}

const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

export function formatBytes(bytes: number): string {
  let value = Math.max(0, Math.floor(bytes));
  let unit = 0;
  while (value >= 1000 && unit < BYTE_UNITS.length - 1) {
    value = Math.floor((value / 1000) * 10) / 10;
    unit += 1;
  }
  const rounded = unit === 0 ? `${value}` : value.toFixed(value < 10 ? 1 : 0);
  return `${rounded} ${BYTE_UNITS[unit]}`;
}

export function formatSpeed(bytesPerSecond: number): string {
  return `${formatBytes(bytesPerSecond)}/s`;
}

export function formatEta(seconds: number): string {
  if (seconds < 0) return '—';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = Math.floor(seconds % 60);
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, '0')}m`;
  if (minutes > 0) return `${minutes}m ${String(rest).padStart(2, '0')}s`;
  return `${rest}s`;
}

export const BADGE_LABELS: Record<string, string> = {
  available: 'In Library',
  partial: 'Partially Available',
  queued: 'In Queue',
  monitored: 'Monitoring',
};

export const libraryBadgeLabel = (status: string | null | undefined): string | null =>
  BADGE_LABELS[status ?? ''] ?? null;

export function libraryBadgeTone(status: string | null | undefined): string {
  switch (status) {
    case 'available':
      return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/35';
    case 'partial':
      return 'bg-amber-500/20 text-amber-300 border-amber-500/35';
    case 'queued':
      return 'bg-sky-500/20 text-sky-300 border-sky-500/35';
    case 'monitored':
      return 'bg-indigo-500/20 text-indigo-200 border-indigo-400/35';
    default:
      return 'bg-slate-800/80 text-slate-300 border-slate-700';
  }
}

export const releaseResolutionChip = (release: ReleaseItem): string | null => {
  const value = `${release.resolution ?? ''} ${release.title}`.toLowerCase();
  if (/2160|4k|uhd/.test(value)) return '4K / 2160p';
  if (/1080/.test(value)) return '1080p';
  if (/720/.test(value)) return '720p';
  return null;
};

export function filterReleases(items: ReleaseItem[], chip: string): ReleaseItem[] {
  if (chip === 'All') return [...items];
  return items.filter((item) => releaseResolutionChip(item) === chip);
}

export function sortReleases(items: ReleaseItem[], mode: 'score' | 'seeds' | 'size'): ReleaseItem[] {
  const ordered = [...items];
  if (mode === 'seeds') ordered.sort((a, b) => b.seeds - a.seeds);
  else if (mode === 'size') ordered.sort((a, b) => a.size_bytes - b.size_bytes);
  else ordered.sort((a, b) => b.score - a.score || b.seeds - a.seeds);
  return ordered;
}

// "Download Best": highest backend score, breaking ties by seeders.
export const bestRelease = (items: ReleaseItem[]): ReleaseItem | null =>
  items.reduce((best: ReleaseItem | null, item) => {
    if (!best) return item;
    if (item.score > best.score || (item.score === best.score && item.seeds > best.seeds)) return item;
    return best;
  }, null);

export const api = {
  async discover(): Promise<DiscoverPayload> {
    return (await request('GET', `${BASE}/discover`)) as DiscoverPayload;
  },

  async trending(
    category: 'movies' | 'tv' | 'anime' | 'top_rated',
    page = 1,
    limit = 20,
  ): Promise<TrendingPayload> {
    return (await request(
      'GET',
      `${BASE}/discover/trending${buildQuery({ category, page, limit })}`,
    )) as TrendingPayload;
  },

  async browse(
    mediaType: 'movie' | 'tv' | 'anime',
    genre?: string,
    page = 1,
    sort?: string,
  ): Promise<BrowsePayload> {
    const sortParam = sort && sort !== 'popular' ? sort : undefined;
    return (await request(
      'GET',
      `${BASE}/discover/browse${buildQuery({ media_type: mediaType, genre, sort: sortParam, page })}`,
    )) as BrowsePayload;
  },

  async genreBrowse(genre: string, mediaType: 'movie' | 'tv'): Promise<Record<string, unknown>> {
    return (await request('GET', `${BASE}/discover/genre${buildQuery({ genre, media_type: mediaType })}`)) as Record<string, unknown>;
  },

  async searchMovies(q: string): Promise<MediaItem[]> {
    return (await request('GET', `${BASE}/search/movies${buildQuery({ q })}`)) as MediaItem[];
  },

  async searchTv(q: string): Promise<MediaItem[]> {
    return (await request('GET', `${BASE}/search/tv${buildQuery({ q })}`)) as MediaItem[];
  },

  async movieDetails(imdbId: string): Promise<MovieDetails> {
    return (await request('GET', `${BASE}/movie/${encodeURIComponent(imdbId)}/details`)) as MovieDetails;
  },

  async tvDetails(showId: number): Promise<TvDetails> {
    return (await request('GET', `${BASE}/tv/${showId}/details`)) as TvDetails;
  },

  async animeDetails(anilistId: number): Promise<AnimeDetails> {
    return (await request('GET', `${BASE}/anime/${anilistId}/details`)) as AnimeDetails;
  },

  async releasesMovie(
    title: string,
    year?: number,
    imdbId?: string,
    altTitle?: string,
  ): Promise<ReleaseItem[]> {
    return (await request(
      'GET',
      `${BASE}/releases/movie${buildQuery({ title, year, imdb_id: imdbId, alt_title: altTitle || undefined })}`,
    )) as ReleaseItem[];
  },

  async releasesTv(
    title: string,
    season?: number,
    episode?: number,
    pack = false,
    anime = false,
    altTitle?: string,
  ): Promise<ReleaseItem[]> {
    return (await request(
      'GET',
      `${BASE}/releases/tv${buildQuery({
        title,
        season,
        episode,
        pack,
        anime: anime ? true : undefined,
        alt_title: altTitle || undefined,
      })}`,
    )) as ReleaseItem[];
  },

  async downloadRelease(release: ReleaseItem, target: Record<string, unknown>, force = false): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/queue/download/release`, { ...release, ...target, force })) as Record<string, unknown>;
  },

  async downloadAll(payload: DownloadAllPayload): Promise<DownloadAllResult> {
    return (await request('POST', `${BASE}/queue/download/all`, payload)) as DownloadAllResult;
  },

  async downloadMagnet(magnet: string): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/queue/download/magnet`, { magnet })) as Record<string, unknown>;
  },

  async importNow(): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/queue/import`)) as Record<string, unknown>;
  },

  async queue(): Promise<QueueItem[]> {
    return (await request('GET', `${BASE}/queue`)) as QueueItem[];
  },

  async queueMusic(): Promise<MusicQueuePayload> {
    // Its own endpoint so `/api/queue` keeps meaning "the daemon's list".
    return (await request('GET', `${BASE}/queue/music`)) as MusicQueuePayload;
  },

  async retryMusicQueue(body: {
    watch_id?: number | null;
    match_key?: string;
    key?: string;
  }): Promise<{ status: string; requeued?: number; watch_ids?: number[]; key?: string }> {
    // A single-track job is retried by its in-memory `key`; watch rows by
    // scope.  Either way the retry only ever adds work: no file is removed.
    return (await request('POST', `${BASE}/queue/music/retry`, body)) as {
      status: string;
      requeued?: number;
      watch_ids?: number[];
      key?: string;
    };
  },

  async clearMusicQueue(body?: {
    watch_id?: number | null;
  }): Promise<{ status: string; hidden: number; singles_forgotten: number }> {
    // "Clear done": dismiss settled rows from the Queue view.  A view
    // operation only - library files and watch memberships are untouched.
    return (await request('POST', `${BASE}/queue/music/clear`, body ?? {})) as {
      status: string;
      hidden: number;
      singles_forgotten: number;
    };
  },

  async queueAction(id: number | string, action: string): Promise<Record<string, unknown>> {
    // Normalize legacy underscore names to the actual FastAPI paths (/priority/up, /priority/down).
    const normalized =
      action === 'priority_up'
        ? 'priority/up'
        : action === 'priority_down'
          ? 'priority/down'
          : action;
    return (await request('POST', `${BASE}/queue/${encodeURIComponent(String(id))}/${normalized}`)) as Record<string, unknown>;
  },

  async removeTorrent(id: number | string, confirm: boolean): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/queue/${encodeURIComponent(String(id))}/delete`, { confirm })) as Record<string, unknown>;
  },

  async library(rescan = false): Promise<LibraryPayload> {
    const query = rescan ? '?rescan=true' : '';
    return (await request('GET', `${BASE}/library${query}`)) as LibraryPayload;
  },

  // The Music Library mirrors the on-disk folders. The empty folder is the
  // root; the cover URLs returned in the payload are same-origin image paths.
  async musicLibrary(folder = ''): Promise<MusicLibraryPayload> {
    return (await request(
      'GET',
      `${BASE}/library/music${buildQuery({ folder })}`,
    )) as MusicLibraryPayload;
  },

  // Both deletion surfaces are confirmed by the caller and recoverable
  // server-side. A file listed by a collection must carry its watch_id (a
  // path-only call is refused); a loose file may be sent with just its path.
  async deleteMusicSong(body: {
    path: string;
    watch_id?: number | null;
    match_key?: string | null;
    confirm: boolean;
  }): Promise<MusicDeletionPayload> {
    return (await request(
      'POST',
      `${BASE}/library/music/song/delete`,
      body,
    )) as MusicDeletionPayload;
  },

  async deleteMusicCollection(body: {
    watch_id: number;
    confirm: boolean;
  }): Promise<MusicDeletionPayload> {
    return (await request(
      'POST',
      `${BASE}/library/music/collection/delete`,
      body,
    )) as MusicDeletionPayload;
  },

  async libraryAction(action: string, kind: 'movie' | 'tv', name: string, confirm = false): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/library/${action}`, { kind, name, confirm })) as Record<string, unknown>;
  },

  async matchLibrary(payload: {
    kind: 'movie' | 'tv';
    name: string;
    external_id: string;
    title?: string | null;
    year?: number | null;
    poster?: string | null;
  }): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/library/match`, payload)) as Record<string, unknown>;
  },

  async series(): Promise<SeriesRow[]> {
    return (await request('GET', `${BASE}/series`)) as SeriesRow[];
  },

  async monitorSeries(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return (await request('POST', `${BASE}/series/monitor`, payload)) as Record<string, unknown>;
  },

  async unmonitorSeries(seriesId: number): Promise<Record<string, unknown>> {
    return (await request('DELETE', `${BASE}/series/${seriesId}`)) as Record<string, unknown>;
  },

  async musicTrending(limit = 30): Promise<MusicTrendingPayload> {
    return (await request('GET', `${BASE}/music/trending${buildQuery({ limit })}`)) as MusicTrendingPayload;
  },

  async musicCurated(limit = 20): Promise<MusicCuratedPayload> {
    return (await request('GET', `${BASE}/music/playlists${buildQuery({ limit })}`)) as MusicCuratedPayload;
  },

  // One genre chart read feeds all three tabs. `genre='0'` is the global chart.
  async musicCharts(
    kind: MusicChartKind = 'songs',
    genre = '0',
    limit = 30,
  ): Promise<MusicChartPayload> {
    return (await request(
      'GET',
      `${BASE}/music/charts${buildQuery({ kind, genre, limit })}`,
    )) as MusicChartPayload;
  },

  // Explicit, user-confirmed repair of existing music paths/tags; the body is
  // the server's confirmation gate, not a secret.
  async musicRepair(confirm = true): Promise<MusicRepairPayload> {
    return (await request('POST', `${BASE}/music/repair`, { confirm })) as MusicRepairPayload;
  },

  async musicStatus(): Promise<MusicStatusPayload> {
    return (await request('GET', `${BASE}/music/status`)) as MusicStatusPayload;
  },

  async musicSearch(q: string, limit = 30): Promise<MusicSearchPayload> {
    return (await request('GET', `${BASE}/music/search${buildQuery({ q, limit })}`)) as MusicSearchPayload;
  },

  async musicPlaylist(url: string): Promise<{ playlist: MusicPlaylistRow; tracks: MusicTrackRow[] }> {
    return (await request('GET', `${BASE}/music/playlist${buildQuery({ url })}`)) as {
      playlist: MusicPlaylistRow;
      tracks: MusicTrackRow[];
    };
  },

  async musicPreview(params: {
    artist: string;
    title: string;
    album?: string;
    duration_ms?: number;
    source?: string;
    source_id?: string;
    seconds?: number;
  }): Promise<MusicPreviewPayload> {
    // The clip is asked for by the row's own identity, so what plays is the
    // recording the same row would download.
    return (await request('GET', `${BASE}/music/preview${buildQuery(params)}`)) as MusicPreviewPayload;
  },

  async musicTrack(payload: {
    artist: string;
    title: string;
    album?: string;
    duration_ms?: number;
    track_number?: number | null;
    source?: string;
    source_id?: string;
    // The selected row's own catalogue identity: forwarded so a downloaded
    // single keeps its embedded cover art and album link.
    album_id?: string;
    cover?: string;
  }): Promise<MusicTrackResult> {
    return (await request('POST', `${BASE}/music/track`, payload)) as MusicTrackResult;
  },

  // One-shot download of a pasted playlist's whole track list: no watch is
  // created, the batch runs at backfill pacing server-side, and the response
  // reports each track's outcome so a partial download is visible.
  // `wait` keeps the inline per-track verdict: the endpoint itself starts the
  // job in the background by default and only reports when asked to wait.
  async musicPlaylistDownload(url: string, wait = false): Promise<MusicPlaylistDownloadPayload> {
    return (await request(
      'POST',
      `${BASE}/music/playlist/download${wait ? '?wait=true' : ''}`,
      { url },
    )) as MusicPlaylistDownloadPayload;
  },

  async searchMusic(q: string, limit = 20): Promise<MusicSearchPayload> {
    return (await request('GET', `${BASE}/search/music${buildQuery({ q, limit })}`)) as MusicSearchPayload;
  },

  async playlists(): Promise<PlaylistWatchRow[]> {
    return (await request('GET', `${BASE}/playlists`)) as PlaylistWatchRow[];
  },

  async addPlaylist(url: string, intervalMinutes?: number): Promise<{ status: string; watch: PlaylistWatchRow }> {
    return (await request(
      'POST',
      `${BASE}/playlists`,
      { url, interval_minutes: intervalMinutes },
    )) as { status: string; watch: PlaylistWatchRow };
  },

  async togglePlaylist(id: number, enabled?: boolean): Promise<{ status: string; watch: PlaylistWatchRow }> {
    const body = enabled === undefined ? undefined : { enabled };
    return (await request(
      'POST',
      `${BASE}/playlists/${encodeURIComponent(String(id))}/toggle`,
      body,
    )) as { status: string; watch: PlaylistWatchRow };
  },

  async checkPlaylist(id: number, wait = false): Promise<PlaylistSweepPayload> {
    return (await request(
      'POST',
      `${BASE}/playlists/${encodeURIComponent(String(id))}/check${wait ? '?wait=true' : ''}`,
    )) as PlaylistSweepPayload;
  },

  async removePlaylist(id: number): Promise<{ status: string; id: number; name: string }> {
    return (await request(
      'DELETE',
      `${BASE}/playlists/${encodeURIComponent(String(id))}`,
    )) as { status: string; id: number; name: string };
  },

  async config(): Promise<ConfigValues> {
    return (await request('GET', `${BASE}/config`)) as ConfigValues;
  },

  async saveConfig(values: Record<string, unknown>): Promise<ConfigValues> {
    const res = (await request('PUT', `${BASE}/config`, values)) as ConfigValues | { status?: string; config?: ConfigValues };
    if (res && typeof res === 'object' && 'config' in res && res.config) {
      return res.config;
    }
    return res as ConfigValues;
  },
};
