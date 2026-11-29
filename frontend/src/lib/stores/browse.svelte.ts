// Reactive browse feed for /movies, /tv, and /anime: paginates /api/discover/browse
// via a bottom sentinel IntersectionObserver (with a MutationObserver fallback in
// jsdom) and preserves the last loaded feed per media-type tab across navigation.
import { api } from '../../lib/api';
import type { BrowsePayload, MediaItem } from '../../lib/api';

declare const globalThis: {
  document?: {
    querySelectorAll: (selector: string) => { length: number; item: (index: number) => unknown };
  };
};

export type BrowseKind = 'movie' | 'tv' | 'anime';

interface GridNode {
  children: { length: number };
}

interface FeedSnapshot {
  items: MediaItem[];
  page: number;
  pageSize: number;
  total: number;
  hasMore: boolean;
  lastCount: number;
  fetched: boolean;
  loading: boolean;
  error: string | null;
  key: string;
  pendingFetch: Promise<BrowsePayload | null>;
}

const feed = $state({
  items: [] as MediaItem[],
  page: 0,
  pageSize: 20,
  total: Infinity,
  hasMore: true,
  lastCount: 0,
  fetched: false,
  loading: false,
  error: null as string | null,
  key: '',
});

const tabCache = new Map<BrowseKind, FeedSnapshot>();
let pendingFetch: Promise<BrowsePayload | null> = Promise.resolve(null);
let queuedKey: string | null = null;
let hookedTarget: unknown = null;
let stopHook = (): void => void 0;

const activeKey = (mediaType: BrowseKind, genre: string, sort = 'popular'): string =>
  `${mediaType} ${genre} ${sort}`;

function syncFeedFrom(entry: FeedSnapshot): void {
  feed.items = entry.items;
  feed.page = entry.page;
  feed.pageSize = entry.pageSize;
  feed.total = entry.total;
  feed.hasMore = entry.hasMore;
  feed.lastCount = entry.lastCount;
  feed.fetched = entry.fetched;
  feed.loading = entry.loading;
  feed.error = entry.error;
  feed.key = entry.key;
  pendingFetch = entry.pendingFetch;
}

function createEntry(key: string): FeedSnapshot {
  return {
    items: [],
    page: 0,
    pageSize: 20,
    total: Infinity,
    hasMore: true,
    lastCount: 0,
    fetched: false,
    loading: false,
    error: null,
    key,
    pendingFetch: Promise.resolve(null),
  };
}

const exhausted = (): boolean => {
  if (!feed.fetched) return false;
  if (!feed.hasMore) return true;
  if (Number.isFinite(feed.total) && feed.items.length >= feed.total) return true;
  if (feed.lastCount === 0 || feed.lastCount < feed.pageSize) return true;
  return false;
};

function rowCount(grid: unknown): number {
  try {
    return (grid as GridNode).children.length;
  } catch {
    return 0;
  }
}

export function resetList(): void {
  feed.items = [];
  feed.page = 0;
  feed.pageSize = 20;
  feed.total = Infinity;
  feed.hasMore = true;
  feed.lastCount = 0;
  feed.fetched = false;
  feed.loading = false;
  feed.error = null;
  queuedKey = null;
}

export function clearBrowseCache(): void {
  tabCache.clear();
  resetList();
  feed.key = '';
}

function appendPage(
  mediaType: BrowseKind,
  genre: string,
  sort: string,
  payload: BrowsePayload,
): void {
  const key = activeKey(mediaType, genre, sort);
  const entry = tabCache.get(mediaType);
  if (!entry || entry.key !== key) return;

  const raw = payload as unknown as Record<string, unknown>;
  const page = Number(raw.page);
  if (page !== entry.page + 1) return;
  const rows = Array.isArray(raw.items) ? (raw.items as MediaItem[]) : [];
  const size = Number(raw.page_size);
  const total = Number(raw.total);
  const declaredHasMore = typeof raw.has_more === 'boolean' ? raw.has_more : null;

  entry.page = page;
  if (size > 0) entry.pageSize = size;
  else if (page === 1 && rows.length > 0) entry.pageSize = rows.length;
  if (Number.isFinite(total)) entry.total = total;
  if (declaredHasMore !== null) entry.hasMore = declaredHasMore;
  else entry.hasMore = rows.length > 0 && rows.length >= entry.pageSize;

  entry.lastCount = rows.length;
  entry.fetched = true;
  entry.loading = false;
  entry.error = null;

  const seen = new Set(
    entry.items.map((item) =>
      String(item.anilist_id ?? item.imdb_id ?? item.tmdb_id ?? item.id ?? item.title ?? ''),
    ),
  );
  const fresh = rows.filter((item) => {
    const id = String(
      item.anilist_id ?? item.imdb_id ?? item.tmdb_id ?? item.id ?? item.title ?? '',
    );
    if (!id || seen.has(id)) return false;
    seen.add(id);
    return true;
  });
  entry.items = [...entry.items, ...fresh];

  if (feed.key === key) syncFeedFrom(entry);
}

export function loadPage(
  mediaType: BrowseKind,
  genre: string,
  page: number,
  sort = 'popular',
): Promise<BrowsePayload | null> {
  const key = activeKey(mediaType, genre, sort);
  let entry = tabCache.get(mediaType);
  if (!entry || entry.key !== key) {
    entry = createEntry(key);
    tabCache.set(mediaType, entry);
  }
  entry.loading = true;
  if (feed.key === key) feed.loading = true;

  const request = api.browse(mediaType, genre, page, sort).then(
    (payload) => {
      appendPage(mediaType, genre, sort, payload);
      return payload;
    },
    (err) => {
      const current = tabCache.get(mediaType);
      if (current && current.key === key) {
        current.loading = false;
        current.error = err instanceof Error ? err.message : 'Could not load titles.';
        if (feed.key === key) syncFeedFrom(current);
      }
      return null;
    },
  );
  entry.pendingFetch = request;
  if (feed.key === key) pendingFetch = request;
  return request;
}

export function refresh(
  mediaType: BrowseKind,
  genre: string,
  sort = 'popular',
): Promise<BrowsePayload | null> {
  const key = activeKey(mediaType, genre, sort);
  const existing = tabCache.get(mediaType);
  if (existing && existing.key === key && (existing.fetched || existing.loading)) {
    syncFeedFrom(existing);
    return existing.pendingFetch;
  }
  const fresh = createEntry(key);
  fresh.loading = true;
  tabCache.set(mediaType, fresh);
  queuedKey = null;
  syncFeedFrom(fresh);
  return loadPage(mediaType, genre, 1, sort);
}

export function loadMore(
  mediaType: BrowseKind,
  genre: string,
  sort = 'popular',
): Promise<BrowsePayload | null> {
  const key = activeKey(mediaType, genre, sort);
  if (feed.key !== key || !feed.fetched || feed.loading || queuedKey === key || exhausted()) {
    return pendingFetch;
  }
  queuedKey = key;
  const next = loadPage(mediaType, genre, feed.page + 1, sort);
  pendingFetch = next.then((payload) => {
    queuedKey = null;
    return payload;
  });
  return pendingFetch;
}

function attachHook(grid: unknown, sentinel: unknown, handle: () => void): () => void {
  try {
    if (typeof IntersectionObserver === 'function' && sentinel) {
      const observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) handle();
        },
        { root: null, rootMargin: '320px 0px' },
      );
      observer.observe(sentinel as Element);
      return (): void => void observer.disconnect();
    }
  } catch {
    // Fall through to MutationObserver in non-browser harnesses.
  }
  try {
    if (typeof MutationObserver === 'function' && grid) {
      const observer = new MutationObserver(() => handle());
      observer.observe(grid as Node, { childList: true });
      return (): void => void observer.disconnect();
    }
  } catch {
    // No observer available.
  }
  return (): void => void 0;
}

export function ensureVisible(
  grid: unknown,
  rows: number,
  onMore: () => void,
  sentinel?: unknown,
): void {
  const target = sentinel ?? grid;
  if (target && target !== hookedTarget) {
    stopHook();
    hookedTarget = target;
    stopHook = attachHook(grid, sentinel ?? grid, onMore);
  }
  if (rows > 0 && !exhausted() && typeof IntersectionObserver !== 'function') {
    onMore();
  }
}

export function gridHost(): unknown {
  const list = globalThis.document?.querySelectorAll('[data-testid="browse-grid"]');
  if (!list || list.length === 0) return null;
  return list.item(list.length - 1);
}

export function sentinelHost(): unknown {
  const list = globalThis.document?.querySelectorAll('[data-testid="browse-sentinel"]');
  if (!list || list.length === 0) return null;
  return list.item(list.length - 1);
}

export function gridRows(): number {
  return rowCount(gridHost());
}

export function visible(): MediaItem[] {
  return feed.items;
}

export function feedGenres(): string[] {
  const seen = new Set<string>();
  for (const item of feed.items) {
    for (const genre of item.genres ?? []) {
      if (genre) seen.add(genre);
    }
  }
  return [...seen].sort();
}

export function isLoading(): boolean {
  return feed.loading;
}

export function errorMessage(): string | null {
  return feed.error;
}

export function hasMore(): boolean {
  return !exhausted();
}

export function noResults(): boolean {
  return feed.fetched && feed.items.length === 0 && feed.error === null;
}

export function lastLoad(): Promise<BrowsePayload | null> {
  return pendingFetch;
}
