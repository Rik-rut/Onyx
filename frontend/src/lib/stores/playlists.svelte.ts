// Watched playlists: the list is cached so /playlists renders instantly on a
// return visit, and every action writes through the API then re-reads, so the
// counts shown are the ones the watch actually has rather than a guess made
// while a sweep was still running.
import { api, ApiError, isDuplicateDownload } from '../../lib/api';
import type { PlaylistSweepPayload, PlaylistWatchRow } from '../../lib/api';

const box = $state({
  watches: [] as PlaylistWatchRow[],
  loaded: false,
  loading: false,
  error: null as string | null,
  actionError: null as string | null,
  fetchedAt: 0,
  lastSweep: null as PlaylistSweepPayload['sweep'] | null,
});

function describeFailure(failure: unknown): string {
  if (failure instanceof ApiError) return `${failure.detail} (HTTP ${failure.status})`;
  return String(failure);
}

export function watches(): PlaylistWatchRow[] {
  return box.watches;
}

export function isLoaded(): boolean {
  return box.loaded;
}

export function isLoading(): boolean {
  return box.loading;
}

export function errorText(): string | null {
  return box.error;
}

export function actionError(): string | null {
  return box.actionError;
}

export function lastSweep(): PlaylistSweepPayload['sweep'] | null {
  return box.lastSweep;
}

export function invalidate(): void {
  box.loaded = false;
  box.fetchedAt = 0;
  box.error = null;
}

export async function refresh(): Promise<void> {
  box.loading = true;
  box.error = null;
  try {
    box.watches = await api.playlists();
    box.loaded = true;
    box.fetchedAt = Date.now();
  } catch (failure) {
    box.error = describeFailure(failure);
  } finally {
    box.loading = false;
  }
}

// A watch list goes stale the moment a sweep starts, so the page re-reads it
// far sooner than the library does.
export function refreshIfStale(maxAgeMs = 15_000): Promise<void> {
  if (box.loaded && Date.now() - box.fetchedAt <= maxAgeMs) return Promise.resolve();
  return refresh();
}

export type AddOutcome = { ok: boolean; message: string; watch?: PlaylistWatchRow };

export async function add(url: string, intervalMinutes?: number): Promise<AddOutcome> {
  try {
    const result = await api.addPlaylist(url, intervalMinutes);
    box.actionError = null;
    await refresh();
    return { ok: true, message: `Watching ${result.watch.name}; its tracks are downloading`, watch: result.watch };
  } catch (failure) {
    if (isDuplicateDownload(failure)) {
      // The link is already watched: surface the existing row rather than
      // adding a second watch that would fight it.
      const detail = failure instanceof ApiError ? failure.detail : 'already watched';
      await refresh();
      return { ok: false, message: detail, watch: box.watches.find((row) => row.url === url) };
    }
    box.actionError = describeFailure(failure);
    return { ok: false, message: describeFailure(failure) };
  }
}

export async function toggle(id: number, enabled?: boolean): Promise<PlaylistWatchRow | null> {
  try {
    const result = await api.togglePlaylist(id, enabled);
    box.actionError = null;
    await refresh();
    return result.watch;
  } catch (failure) {
    box.actionError = describeFailure(failure);
    return null;
  }
}

export async function checkNow(id: number): Promise<PlaylistSweepPayload | null> {
  try {
    const result = await api.checkPlaylist(id);
    if (result.sweep) box.lastSweep = result.sweep;
    box.actionError = null;
    await refresh();
    return result;
  } catch (failure) {
    box.actionError = describeFailure(failure);
    return null;
  }
}

export async function remove(id: number): Promise<string | null> {
  try {
    const result = await api.removePlaylist(id);
    box.actionError = null;
    await refresh();
    return result.name;
  } catch (failure) {
    box.actionError = describeFailure(failure);
    return null;
  }
}
