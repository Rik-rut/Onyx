// Client-side show/movie grouping for the Download Queue.
// Uses backend-provided group metadata when present and falls back cleanly
// to parsing raw torrent release names (including `+`-encoded magnet names
// and site prefixes like `www.UIndex.org - `).
import type { QueueItem } from './api';
import { statusGroup } from './stores/queue.svelte';

export interface TorrentGroup<T extends QueueItem = QueueItem> {
  key: string;
  title: string;
  mediaType: 'tv' | 'movie' | 'other';
  year: number | null;
  imdbId: string | null;
  tmdbId: number | null;
  rows: T[];
  activeCount: number;
  seedingCount: number;
  pausedCount: number;
  progress: number;
  downloadRate: number;
  uploadRate: number;
  totalSize: number;
}

const SITE_PREFIX_RE = /^\s*(?:www\.[a-z0-9-]+(?:\.[a-z0-9-]+)+\s*[-–—:|]+\s*)/i;
const EP_TAG_RE = /\bS(\d{1,2})E(\d{1,2})\b/i;
const SEASON_TAG_RE = /\b(?:S(\d{1,2})|Season[\s._-]+(\d{1,2}))\b/i;
const RELEASE_STOP_RE =
  /\b(?:\d{3,4}p|4k|uhd|bluray|blu-ray|brrip|bdrip|webrip|web-dl|webdl|web|hdtv|dvdrip|hdrip|remux|x26[45]|h26[45]|hevc|avc|aac|ac3|dts|ddp|10bit|8bit|s\d{1,2}e\d{1,2}|s\d{1,2}|season\s+\d{1,2}|complete|yts|yify)\b/i;
const YEAR_RE = /\b((?:19|20)\d{2})\b/;

function normalizeKey(value: string): string {
  return value
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

export function parseEpisodeTag(row: QueueItem): { season: number | null; episode: number | null } {
  let season = typeof row.season === 'number' ? row.season : null;
  let episode = typeof row.episode === 'number' ? row.episode : null;
  const decoded = (row.name || '').replace(/\+/g, ' ');
  if (season === null || episode === null) {
    const ep = EP_TAG_RE.exec(decoded);
    if (ep) {
      if (season === null) season = Number(ep[1]);
      if (episode === null) episode = Number(ep[2]);
    } else if (season === null) {
      const s = SEASON_TAG_RE.exec(decoded);
      if (s) season = Number(s[1] ?? s[2]);
    }
  }
  return { season, episode };
}

export function episodeLabel(row: QueueItem): string | null {
  const { season, episode } = parseEpisodeTag(row);
  if (season !== null && episode !== null) {
    return `S${String(season).padStart(2, '0')}E${String(episode).padStart(2, '0')}`;
  }
  if (season !== null) {
    return `S${String(season).padStart(2, '0')}`;
  }
  return null;
}

export function parseQueueTitle(name: string): { title: string; year: number | null } {
  const cleaned = (name || '')
    .replace(/\+/g, ' ')
    .replace(SITE_PREFIX_RE, '')
    .replace(/[\[\]()]/g, ' ')
    .replace(/[._]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();

  let working = cleaned;
  let year: number | null = null;

  const stopMatch = RELEASE_STOP_RE.exec(working);
  if (stopMatch && stopMatch.index > 0) {
    working = working.slice(0, stopMatch.index).trim();
  }

  const yearMatch = YEAR_RE.exec(working);
  if (yearMatch && yearMatch.index > 0) {
    year = Number(yearMatch[1]);
    working = working.slice(0, yearMatch.index).trim();
  }

  const title = working.replace(/[-–—:\s]+$/g, '').trim() || cleaned || name;
  return { title, year };
}

function resolveRowGroupMeta(row: QueueItem): {
  key: string;
  title: string;
  mediaType: 'tv' | 'movie' | 'other';
  year: number | null;
} {
  const ep = parseEpisodeTag(row);
  const parsed = parseQueueTitle(row.name);
  const title = (row.group_title && row.group_title.trim()) || parsed.title || row.name;
  const year = typeof row.year === 'number' ? row.year : parsed.year;

  let mediaType: 'tv' | 'movie' | 'other' = 'other';
  if (
    row.media_type === 'tv' ||
    row.tmdb_id != null ||
    ep.season !== null ||
    ep.episode !== null
  ) {
    mediaType = 'tv';
  } else if (row.media_type === 'movie' || row.imdb_id) {
    mediaType = 'movie';
  }

  if (row.group_key && row.group_key.trim()) {
    return { key: row.group_key.trim(), title, mediaType, year };
  }

  const norm = normalizeKey(title) || normalizeKey(row.name) || String(row.id);
  if (mediaType === 'tv') {
    return {
      key: row.tmdb_id != null ? `tv:tmdb:${row.tmdb_id}` : `tv:${norm}`,
      title,
      mediaType,
      year,
    };
  }
  if (mediaType === 'movie') {
    return {
      key: row.imdb_id ? `movie:imdb:${row.imdb_id}` : `movie:${norm}`,
      title,
      mediaType,
      year,
    };
  }
  return { key: `other:${norm}`, title, mediaType, year };
}

/**
 * Group torrent rows by show or movie while preserving first-seen group order.
 * Within a TV show group, items sort cleanly by season and episode ascending.
 */
export function groupTorrents<T extends QueueItem>(rows: T[]): TorrentGroup<T>[] {
  const groups: TorrentGroup<T>[] = [];
  const byKey = new Map<string, TorrentGroup<T>>();
  const byNormMedia = new Map<string, TorrentGroup<T>>();

  for (const row of rows) {
    const meta = resolveRowGroupMeta(row);
    const normTitle = normalizeKey(meta.title);
    const normBucket = normTitle ? `${meta.mediaType}:${normTitle}` : '';

    let group = byKey.get(meta.key) ?? (normBucket ? byNormMedia.get(normBucket) : undefined);
    if (!group) {
      group = {
        key: meta.key,
        title: meta.title,
        mediaType: meta.mediaType,
        year: meta.year,
        imdbId: row.imdb_id ?? null,
        tmdbId: row.tmdb_id ?? null,
        rows: [],
        activeCount: 0,
        seedingCount: 0,
        pausedCount: 0,
        progress: 0,
        downloadRate: 0,
        uploadRate: 0,
        totalSize: 0,
      };
      byKey.set(meta.key, group);
      if (normBucket) byNormMedia.set(normBucket, group);
      groups.push(group);
    } else {
      byKey.set(meta.key, group);
      if (!group.imdbId && row.imdb_id) group.imdbId = row.imdb_id;
      if (group.tmdbId == null && row.tmdb_id != null) group.tmdbId = row.tmdb_id;
      if (group.year == null && meta.year != null) group.year = meta.year;
    }

    group.rows.push(row);
    const bucket = statusGroup(row);
    if (bucket === 'active') group.activeCount += 1;
    else if (bucket === 'seeding') group.seedingCount += 1;
    else group.pausedCount += 1;
    group.downloadRate += row.rate_download || 0;
    group.uploadRate += row.rate_upload || 0;
    group.totalSize += row.total_size || 0;
  }

  for (const group of groups) {
    if (group.rows.length > 1 && group.mediaType === 'tv') {
      group.rows.sort((a, b) => {
        const ea = parseEpisodeTag(a);
        const eb = parseEpisodeTag(b);
        const sa = ea.season ?? 9999;
        const sb = eb.season ?? 9999;
        if (sa !== sb) return sa - sb;
        const pa = ea.episode ?? 9999;
        const pb = eb.episode ?? 9999;
        if (pa !== pb) return pa - pb;
        return a.name.localeCompare(b.name);
      });
    }
    const sum = group.rows.reduce(
      (acc, item) => acc + Math.min(100, Math.max(0, item.progress)),
      0,
    );
    group.progress = group.rows.length > 0 ? Math.round(sum / group.rows.length) : 0;
  }

  return groups;
}
