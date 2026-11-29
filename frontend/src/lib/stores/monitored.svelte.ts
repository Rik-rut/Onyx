// Cached Monitored Series store (/api/series) so returning to /monitored
// renders immediately without a blocking skeleton.
import { api, ApiError } from '../../lib/api';
import type { SeriesRow } from '../../lib/api';

const state = $state({
  series: [] as SeriesRow[],
  loaded: false,
  loading: false,
  error: null as string | null,
  fetchedAt: 0,
});

let pending: Promise<void> | null = null;

export function series(): SeriesRow[] {
  return state.series;
}

export function isLoaded(): boolean {
  return state.loaded;
}

export function isLoading(): boolean {
  return state.loading;
}

export function errorText(): string | null {
  return state.error;
}

export function removeLocal(seriesId: number): void {
  state.series = state.series.filter((item) => item.id !== seriesId);
}

export function invalidate(): void {
  state.loaded = false;
  state.fetchedAt = 0;
  state.error = null;
}

export async function refresh(): Promise<void> {
  if (pending) return pending;
  state.loading = true;
  state.error = null;
  pending = api.series().then(
    (rows) => {
      state.series = rows;
      state.loaded = true;
      state.loading = false;
      state.error = null;
      state.fetchedAt = Date.now();
      pending = null;
    },
    (failure) => {
      state.loading = false;
      state.error = failure instanceof ApiError ? failure.detail : String(failure);
      pending = null;
      throw failure;
    },
  );
  return pending;
}

export async function refreshIfStale(maxAgeMs = 60_000): Promise<void> {
  if (state.loaded && Date.now() - state.fetchedAt <= maxAgeMs) return;
  try {
    await refresh();
  } catch {
    // Error is recorded in `state.error` for the view to render.
  }
}
