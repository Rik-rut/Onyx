import { expect, test } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { flushSync } from 'svelte';
import QueuePage from '../src/components/QueuePage.svelte';
import ConfirmDialog from '../src/components/ConfirmDialog.svelte';
import { currentPath, route } from '../src/lib/router.svelte';
import { formatBytes, formatEta, formatSpeed } from '../src/lib/api';
import { answerConfirmation, confirmation } from '../src/lib/stores/ui.svelte';
import {
  backendDown,
  refreshFromRest,
  retryDelayMs,
  statusGroup,
  torrents,
  music,
  musicInFlight,
  musicTotal,
  wsConnected,
} from '../src/lib/stores/queue.svelte';

interface FetchOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: string;
}
interface Fetched {
  ok: boolean;
  status: number;
  statusText: string;
  text: () => Promise<string>;
}

declare const globalThis: {
  fetch: (path: string, options?: FetchOptions) => Fetched;
  WebSocket?: (url: string) => {
    send(data: string): void;
    close(): void;
    addEventListener(type: string, handler: (event: { data?: string }) => void): void;
  };
};

const realFetch = globalThis.fetch;

// jsdom's global WebSocket is the broken browser shim (ws/browser.js); removing
// it exercises the stores' documented REST fallback path in page tests.
globalThis.WebSocket = undefined;

// Router navigations call scrollTo; jsdom does not implement it.
window.scrollTo = () => {};

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries: number = 24) => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    if (done()) return;
    await flush();
  }
};
// Action buttons disable while their request is in flight and re-enable only
// after the follow-up refresh re-renders them. A synchronous first check can
// observe the pre-click DOM (the disabled re-render is still a pending
// microtask), so waits between chained actions settle on macrotasks and only
// check after the first boundary: every pending microtask, including
// Svelte's re-renders, has run by then.
const settleActions = async (done: () => boolean, tries: number = 40) => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
    if (done()) return;
  }
};

const activeRow = {
  id: 7,
  infohash: 'aaa7',
  name: 'Heat.2025.1080p.WEB.h264',
  progress: 42.5,
  status_code: 4,
  status: 'Downloading',
  rate_download: 1_500_000,
  rate_upload: 0,
  eta: 5_400,
  total_size: 8_000_000_000,
  media_type: 'movie',
  seeds: 61,
  created_at: 1_733_000_000,
  uploaded: 3_400_000_000,
  imdb_id: 'tt888',
};
const pausedRow = {
  id: 8,
  infohash: 'bbb8',
  name: 'The.Last.of.Us.S1E1',
  progress: 10,
  status_code: 0,
  status: 'Paused',
  rate_download: 0,
  rate_upload: 4_000,
  eta: -1,
  total_size: 512_000_000,
  media_type: 'tv',
  tmdb_id: 1403,
};
const erroredRow = {
  id: 9,
  infohash: 'ccc9',
  name: 'Broken.2024.720p',
  progress: 0,
  status_code: -1,
  status: 'Failed',
  rate_download: 0,
  rate_upload: 0,
  eta: -1,
  total_size: 900_000_000,
  media_type: null,
};
const queuedRow = {
  id: 10,
  infohash: 'ddd10',
  name: 'Dune.Part.Two.2021.4K',
  progress: 0,
  status_code: 3,
  status: 'Queue Pending',
  rate_download: 0,
  rate_upload: 0,
  eta: -1,
  total_size: 700_000_000,
  media_type: null,
};
const seedingRow = {
  id: 11,
  infohash: 'eee11',
  name: 'Planet.Earth.2024.2160p',
  progress: 100,
  status_code: 6,
  status: 'Seeding',
  rate_download: 0,
  rate_upload: 2_500_000,
  eta: -1,
  total_size: 12_000_000_000,
  media_type: null,
  seeds: 120,
  created_at: 1_732_900_000,
  uploaded: 12_000_000_000,
};

const allRows = [activeRow, pausedRow, erroredRow, queuedRow, seedingRow];

let failing = false;
let removedIds: number[] = [];
let calls: string[] = [];
let posts: Array<{ path: string; body: unknown }> = [];

// The music group's rows and counts, as the server caps them. Empty by
// default so the torrent assertions above stay about torrents. The torrent
// rows are swappable so one test can exercise the music-only page.
let musicPayload: {
  tracks: Array<Record<string, unknown>>;
  collections?: Array<Record<string, unknown>>;
  total: number;
  in_flight: number;
} = {
  tracks: [],
  total: 0,
  in_flight: 0,
};
let torrentRows: Array<Record<string, unknown>> = allRows;

const resetMock = () => {
  failing = false;
  removedIds = [];
  calls = [];
  posts = [];
  musicPayload = { tracks: [], total: 0, in_flight: 0 };
  torrentRows = allRows;
};

const ok = (payload: unknown): Fetched => ({
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify(payload),
});

function serve(path: string, options?: FetchOptions): Fetched {
  calls.push(path);
  const [bare] = path.split('?');
  if (options?.method && options.method !== 'GET') {
    posts.push({ path: bare, body: options.body ? JSON.parse(options.body) : null });
  }
  if (failing) return { ok: false, status: 503, statusText: 'down', text: async () => '' };
  if (bare === '/api/queue') {
    return ok(torrentRows.filter((row) => !removedIds.includes(Number(row.id))));
  }
  if (bare === '/api/queue/music') return ok(musicPayload);
  if (bare === '/api/queue/music/retry') return ok({ status: 'retrying', requeued: 1 });
  if (bare === '/api/queue/music/clear') return ok({ status: 'cleared', hidden: 2, singles_forgotten: 0 });
  if (/^\/api\/queue\/\d+\/(pause|resume|priority\/up|priority\/down)$/.test(bare)) return ok({ status: 'ok' });
  if (bare === '/api/queue/download/magnet') return ok({ status: 'queued' });
  if (bare === '/api/queue/import') return ok({ status: 'imported' });
  if (/^\/api\/queue\/\d+\/delete$/.test(bare)) {
    removedIds.push(Number(bare.split('/')[3]));
    return ok({ status: 'removed' });
  }
  throw new Error(`unmocked path ${bare}`);
}

globalThis.fetch = (path: string, options?: FetchOptions) => serve(path, options);

const rowNodes = (container: HTMLElement): Element[] =>
  Array.from(container.querySelectorAll('[data-testid="queue-row"]'));
const rowIds = (container: HTMLElement): Array<string | null> =>
  rowNodes(container).map((node) => node.getAttribute('data-id'));

test('status pills filter the visible torrents; All is the default and formatted cells remain', async () => {
  resetMock();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await flush();

  const pills = () => Array.from(rendered.container.querySelectorAll<HTMLButtonElement>('[data-testid="queue-filter-pill"]'));
  expect(pills().map((pill) => pill.textContent)).toEqual(['All', 'Active', 'Seeding', 'Paused']);
  expect(pills().map((pill) => pill.getAttribute('data-filter'))).toEqual(['all', 'active', 'seeding', 'paused']);
  expect(pills()[0].getAttribute('data-active')).toBe('true');
  expect(pills()[0].getAttribute('aria-pressed')).toBe('true');
  expect(rowIds(rendered.container)).toEqual(['7', '8', '9', '10', '11']);

  // One shared list is filtered in place, rather than static status sections.
  pills()[2].click();
  flushSync(() => {});
  expect(rowIds(rendered.container)).toEqual(['11']);
  expect(rowNodes(rendered.container)[0].getAttribute('data-group')).toBe('seeding');
  expect(pills()[2].getAttribute('data-active')).toBe('true');
  expect(pills()[0].getAttribute('data-active')).toBe('false');

  pills()[3].click();
  flushSync(() => {});
  expect(rowIds(rendered.container)).toEqual(['8']);
  expect(rowNodes(rendered.container)[0].getAttribute('data-group')).toBe('paused');

  // Pending and failed rows share the Active bucket via statusGroup.
  pills()[1].click();
  flushSync(() => {});
  expect(rowIds(rendered.container)).toEqual(['7', '9', '10']);
  expect(statusGroup(queuedRow)).toBe('active');

  pills()[0].click();
  flushSync(() => {});
  expect(rowIds(rendered.container)).toEqual(['7', '8', '9', '10', '11']);
  expect(rendered.container.querySelector('[data-testid="queue-empty"]')).toBeNull();

  // Retained cell formatting: progress bar, eta, bytes, speed, seeds, date.
  const activeNode = rendered.container.querySelector('[data-testid="queue-row"][data-id="7"]');
  const bar = activeNode.querySelector('[data-testid="progress_percent"]');
  expect(bar.getAttribute('style')).toContain('width: 42.5%');
  expect(bar.getAttribute('data-progress')).toBe('42.5');
  expect(activeNode.querySelector('[data-testid="queue-eta"]').textContent).toBe(formatEta(5_400));
  expect(activeNode.querySelector('[data-testid="queue-size"]').textContent).toBe(formatBytes(8_000_000_000));
  expect(activeNode.querySelector('[data-testid="queue-download-rate"]').textContent).toBe(formatSpeed(1_500_000));
  expect(activeNode.querySelector('[data-testid="queue-uploaded"]').textContent).toBe(formatBytes(3_400_000_000));
  expect(activeNode.querySelector('[data-testid="queue-seeds"]').textContent).toBe('61');
  expect(activeNode.querySelector('[data-testid="queue-added"]').textContent).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  const pausedNode = rendered.container.querySelector('[data-testid="queue-row"][data-id="8"]');
  expect(pausedNode.querySelector('[data-testid="queue-eta"]').textContent).toBe('—');
  expect(pausedNode.querySelector('[data-testid="queue-seeds"]').textContent).toBe('0');

  // Overall progress still averages every torrent, regardless of the filter.
  const overall = rendered.container.querySelector('[data-testid="queue-overall-progress-fill"]');
  expect(overall.getAttribute('data-progress')).toBe('31');
  expect(overall.getAttribute('style')).toContain('width: 31%');

  // Retained pause/resume controls and live socket indicator.
  expect(activeNode.querySelector('[data-testid="queue-pause"]')).toBeTruthy();
  expect(pausedNode.querySelector('[data-testid="queue-resume"]')).toBeTruthy();
  expect(activeNode.querySelector('[data-testid="queue-pause"]').textContent).toBe('Pause');
  activeNode.querySelector('[data-testid="queue-pause"]').click();
  pausedNode.querySelector('[data-testid="queue-resume"]').click();
  await settle(() => calls.includes('/api/queue/7/pause'));
  await settle(() => calls.includes('/api/queue/8/resume'));
  expect(calls.includes('/api/queue/7/pause')).toBe(true);
  expect(calls.includes('/api/queue/8/resume')).toBe(true);
  expect(wsConnected()).toBe(false);
  expect(rendered.container.querySelector('[data-testid="queue-connection"]').getAttribute('data-connected')).toBe('false');
  expect(rendered.container.querySelector('[data-testid="queue-connection-label"]').textContent).toBe('REST refresh fallback');

  // Raw Transmission status strings never surface inside a row.
  for (const [id, raw] of [['7', 'Downloading'], ['8', 'Paused'], ['9', 'Failed'], ['10', 'Queue Pending'], ['11', 'Seeding']]) {
    expect(rendered.container.querySelector(`[data-testid="queue-row"][data-id="${id}"]`).textContent).not.toContain(raw);
  }
});

test('magnet ingestion bar posts a magnet and Run Import Now posts an import', async () => {
  resetMock();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await flush();

  const input = rendered.container.querySelector<HTMLInputElement>('[data-testid="magnet-input"]');
  const submit = rendered.container.querySelector<HTMLButtonElement>('[data-testid="magnet-submit"]');
  expect(input).toBeTruthy();
  expect(submit.disabled).toBe(true);

  await fireEvent.input(input, { target: { value: '  magnet:?xt=urn:btih:abc123  ' } });
  flushSync(() => {});
  expect(submit.disabled).toBe(false);
  submit.click();
  await settle(() => posts.some((post) => post.path === '/api/queue/download/magnet') && input.value === '');

  expect(posts.find((post) => post.path === '/api/queue/download/magnet')?.body).toEqual({
    magnet: 'magnet:?xt=urn:btih:abc123',
  });
  expect(input.value).toBe('');
  expect(submit.disabled).toBe(true);
  expect(calls.includes('/api/queue')).toBe(true);

  rendered.container.querySelector<HTMLButtonElement>('[data-testid="import-now"]').click();
  await settle(() => posts.some((post) => post.path === '/api/queue/import'));
  expect(posts.some((post) => post.path === '/api/queue/import')).toBe(true);
});

test('priority buttons post queue actions without navigating', async () => {
  resetMock();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await flush();
  const before = currentPath();

  const row = rendered.container.querySelector('[data-testid="queue-row"][data-id="7"]');
  row.querySelector('[data-testid="priority-up"]').click();
  await settle(() => posts.some((post) => post.path === '/api/queue/7/priority/up'));
  row.querySelector('[data-testid="priority-down"]').click();
  await settle(() => posts.some((post) => post.path === '/api/queue/7/priority/down'));

  expect(posts.some((post) => post.path === '/api/queue/7/priority/up')).toBe(true);
  expect(posts.some((post) => post.path === '/api/queue/7/priority/down')).toBe(true);
  expect(currentPath()).toBe(before);
});

test('delete is confirmation-gated through the global ConfirmDialog', async () => {
  resetMock();
  const rendered = render(QueuePage);
  const dialog = render(ConfirmDialog);
  await refreshFromRest();
  await flush();

  const targetRow = () => rendered.container.querySelector('[data-testid="queue-row"][data-id="7"]');
  const deleteButton = targetRow().querySelector('[data-testid="delete-torrent"]');
  expect(deleteButton.textContent).toBe('Cancel + delete');
  deleteButton.click();
  await flush();

  // The delete pauses while the dialog awaits its answer.
  expect(confirmation()?.id).toBe('cancelDownload');
  expect(confirmation()?.kind).toBe('danger');
  expect(confirmation()?.message).toBe('Remove "Heat.2025.1080p.WEB.h264" from the queue?');
  expect(dialog.container.querySelector('[data-testid="confirm-dialog"]')).toBeTruthy();
  expect(dialog.container.querySelector('[data-testid="confirm-message"]').textContent).toBe(confirmation()?.message);
  expect(posts.some((post) => post.path === '/api/queue/7/delete')).toBe(false);
  expect(targetRow()).toBeTruthy();

  // Accepting in the dialog performs POST delete + a fresh snapshot.
  dialog.container.querySelector('[data-testid="confirm-accept"]').click();
  await settle(() => torrents().every((row) => Number(row.id) !== 7));
  await flush();
  expect(posts.find((post) => post.path === '/api/queue/7/delete')?.body).toEqual({ confirm: true });
  expect(torrents().every((row) => Number(row.id) !== 7)).toBe(true);
  expect(targetRow()).toBeNull();
  expect(confirmation()).toBeNull();

  // Refusing via the dialog keeps the row and never sends the delete.
  const otherRow = rendered.container.querySelector('[data-testid="queue-row"][data-id="10"]');
  otherRow.querySelector('[data-testid="delete-torrent"]').click();
  await flush();
  expect(confirmation()?.message).toBe('Remove "Dune.Part.Two.2021.4K" from the queue?');
  dialog.container.querySelector('[data-testid="confirm-cancel"]').click();
  await flush();
  expect(confirmation()).toBeNull();
  expect(posts.some((post) => post.path === '/api/queue/10/delete')).toBe(false);
  expect(torrents().some((row) => Number(row.id) === 10)).toBe(true);

  // The exported helper still resolves a pending confirmation directly.
  answerConfirmation(false);
  expect(confirmation()).toBeNull();
});

test('a dead backend raises the retry countdown and Retry Now recovers', async () => {
  resetMock();
  failing = true;
  const rendered = render(QueuePage);
  await refreshFromRest();
  await refreshFromRest();
  for (let attempt = 0; attempt < 6 && retryDelayMs() < 15_000; attempt += 1) await refreshFromRest();
  await settle(() => backendDown() && retryDelayMs() === 15_000);
  expect(backendDown()).toBe(true);

  const countdown = rendered.container.querySelector('[data-testid="retry-countdown"]');
  expect(countdown.getAttribute('data-retry-ms')).toBe(String(retryDelayMs()));
  expect(countdown.textContent).toContain(`${formatEta(retryDelayMs() / 1000)} until the next queue retry`);

  failing = false;
  rendered.container.querySelector('[data-testid="queue-retry-now"]').click();
  await settle(() => torrents().length === allRows.length && retryDelayMs() === 1_000);
  await flush();
  expect(backendDown()).toBe(false);
  expect(rendered.container.querySelector('[data-testid="retry-countdown"]')).toBeNull();
  expect(rowIds(rendered.container).length).toBe(allRows.length);
  expect(calls.includes('/api/queue')).toBe(true);
});

test('row clicks jump to the match route', async () => {
  resetMock();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await flush();

  const nameLink = (id: string) => rendered.container.querySelector(`[data-testid="queue-row"][data-id="${id}"] [data-testid="queue-name"]`);

  nameLink('7').click();
  await flush();
  expect(currentPath()).toBe('/movie/tt888');

  nameLink('8').click();
  await flush();
  expect(currentPath()).toBe('/tv/1403');

  nameLink('9').click();
  await flush();
  expect(currentPath()).toBe('/library');
  expect(route()?.params?.q).toBe('Broken.2024.720p');

  nameLink('11').click();
  await flush();
  expect(currentPath()).toBe('/library');
  expect(route()?.params?.q).toBe('Planet.Earth.2024.2160p');

  globalThis.fetch = realFetch;
});

// Two watched/manual collections plus one in-memory single-track job, with
// a failed row in each collection and one finished manual collection. The
// row list stays capped while the collection counts stay exact.
const deepCutsCollection = {
  watch_id: 1,
  name: 'Deep Cuts',
  cover: '',
  folder: 'Aurora/Singles',
  kind: 'playlist',
  manual_only: false,
  done: 1,
  failed: 1,
  in_flight: 1,
  total: 3,
};

const nightDriveCollection = {
  watch_id: 2,
  name: 'Night Drive',
  cover: '',
  folder: 'VA/Night Drive',
  kind: 'playlist',
  manual_only: true,
  done: 1,
  failed: 0,
  in_flight: 0,
  total: 1,
};

const musicTrack = (overrides: Record<string, unknown>): Record<string, unknown> => ({
  watch_name: 'Deep Cuts',
  state: 'queued',
  title: 'Untitled',
  artist: 'Aurora',
  album: 'Singles',
  track_number: 1,
  position: 1,
  destination: '',
  reason: '',
  media_type: 'music',
  ...overrides,
});

const mixedMusicPayload = (): typeof musicPayload => ({
  tracks: [
    musicTrack({ key: '1:T1', watch_id: 1, state: 'downloading', title: 'Nomad', folder: 'Aurora/Singles' }),
    musicTrack({
      key: '1:T2',
      watch_id: 1,
      state: 'completed',
      title: 'Woken',
      destination: 'Aurora/Singles/02 - Woken.m4a',
      folder: 'Aurora/Singles',
    }),
    musicTrack({
      key: '1:T3',
      match_key: 'aurora|missed one',
      watch_id: 1,
      state: 'failed',
      title: 'Missed One',
      reason: 'no audio within 3s of the expected 3:00',
      folder: 'Aurora/Singles',
    }),
    musicTrack({
      key: '2:T1',
      watch_id: 2,
      watch_name: 'Night Drive',
      state: 'completed',
      title: 'Midlane',
      artist: 'Various',
      album: 'Night Drive',
      destination: 'VA/Night Drive/01 - Midlane.m4a',
      folder: 'VA/Night Drive',
    }),
    musicTrack({
      key: 'single:youtube:abc',
      watch_id: null,
      watch_name: '',
      single: true,
      state: 'failed',
      title: 'Lone Single',
      artist: 'Nobody',
      album: '',
      track_number: null,
      position: 0,
      reason: 'video unavailable',
    }),
  ],
  collections: [deepCutsCollection, nightDriveCollection],
  total: 5,
  in_flight: 1,
});

const cellText = (scope: ParentNode, testid: string): string =>
  scope.querySelector(`[data-testid="${testid}"]`)?.textContent?.trim() ?? '';
const collectionNodes = (container: HTMLElement): Element[] =>
  Array.from(container.querySelectorAll('[data-testid="queue-music-collection"]'));
const rowTitles = (container: HTMLElement): string[] =>
  Array.from(container.querySelectorAll('[data-testid="queue-music-row"]')).map((node) =>
    cellText(node, 'queue-music-name'),
  );
const viewTab = (container: HTMLElement, view: string): HTMLButtonElement =>
  container.querySelector(`[data-testid="queue-view-tab"][data-view="${view}"]`) as HTMLButtonElement;

// Render the page with the mixed music fixture and wait for the grouped
// view to paint: the music group is a second source, so one flush is never
// assumed to be enough for two requests.
const renderWithMusic = async () => {
  globalThis.fetch = (path: string, options?: FetchOptions) => serve(path, options);
  resetMock();
  musicPayload = mixedMusicPayload();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await settle(() => rendered.container.querySelector('[data-testid="queue-music-collection"]') !== null);
  return rendered;
};

test('the view switcher focuses All, Torrents, or Music', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;

  const tabs = Array.from(container.querySelectorAll<HTMLButtonElement>('[data-testid="queue-view-tab"]'));
  expect(tabs.map((tab) => tab.getAttribute('data-view'))).toEqual(['all', 'torrents', 'music']);
  expect(viewTab(container, 'all').getAttribute('data-active')).toBe('true');
  expect(viewTab(container, 'all').textContent).toContain('All');
  expect(viewTab(container, 'torrents').textContent).toContain('Torrents');
  expect(viewTab(container, 'music').textContent).toContain('Music');

  // All keeps both sources on one page.
  expect(container.querySelector('[data-testid="queue-list"]')).toBeTruthy();
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeTruthy();

  // Music focuses the music source: the daemon controls step aside.
  viewTab(container, 'music').click();
  flushSync(() => {});
  expect(container.querySelector('[data-testid="queue-list"]')).toBeNull();
  expect(container.querySelector('[data-testid="magnet-bar"]')).toBeNull();
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeTruthy();
  expect(rowTitles(container)).toContain('Lone Single');

  // Torrents focuses the daemon list: the music group steps aside and the
  // torrent list is unchanged by the music's presence.
  viewTab(container, 'torrents').click();
  flushSync(() => {});
  expect(rowIds(container)).toEqual(['7', '8', '9', '10', '11']);
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeNull();

  viewTab(container, 'all').click();
  flushSync(() => {});
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeTruthy();
  globalThis.fetch = realFetch;
});

test('music rows group by collection with exact progress and library links', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;

  // Collections first in server order, single-track jobs grouped last.
  const groups = collectionNodes(container);
  expect(groups.map((node) => node.getAttribute('data-watch-id'))).toEqual(['1', '2', '']);
  expect(groups.map((node) => cellText(node, 'queue-music-collection-name'))).toEqual([
    'Deep Cuts',
    'Night Drive',
    'Single tracks',
  ]);

  // A manual one-shot groups like a watch, and says so.
  expect(cellText(groups[1], 'queue-music-manual')).toBe('Manual');
  expect(groups[0].querySelector('[data-testid="queue-music-manual"]')).toBeNull();

  // No artwork: the header falls back to initials, never to a broken image.
  expect(cellText(groups[0], 'queue-music-collection-cover-fallback')).toBe('DC');
  expect(groups[0].querySelector('[data-testid="queue-music-collection-cover"]')).toBeNull();

  // The collection's exact counts drive progress even though the row list
  // is capped: Deep Cuts is 1 of 3 done with 1 failed and 1 fetching.
  const fill = groups[0].querySelector('[data-testid="queue-music-progress-fill"]');
  expect(fill.getAttribute('data-progress')).toBe('33');
  expect(fill.getAttribute('data-done')).toBe('1');
  expect(fill.getAttribute('data-total')).toBe('3');
  expect(fill.getAttribute('style')).toContain('width: 33%');
  const progressLabel = cellText(groups[0], 'queue-music-collection-progress-label');
  expect(progressLabel).toContain('1/3 acquired');
  expect(progressLabel).toContain('1 failed');
  expect(progressLabel).toContain('1 fetching');

  // The finished manual collection links to its library folder.
  const openLink = groups[1].querySelector('[data-testid="queue-music-open-library"]') as HTMLAnchorElement;
  expect(openLink.getAttribute('href')).toBe(`/library?kind=music&folder=${encodeURIComponent('VA/Night Drive')}`);

  // An unfinished collection does not offer the group link; its acquired
  // row still says where the track landed. Row links live inside the row
  // list, so the group-level check excludes them.
  const groupLevelLinks = Array.from(
    groups[0].querySelectorAll('[data-testid="queue-music-open-library"]'),
  ).filter((node) => !node.closest('[data-testid="queue-music-rows"]'));
  expect(groupLevelLinks).toHaveLength(0);
  const acquiredRow = groups[0].querySelector('[data-testid="queue-music-row"][data-state="completed"]');
  const rowLink = acquiredRow.querySelector('[data-testid="queue-music-open-library"]') as HTMLAnchorElement;
  expect(rowLink.getAttribute('href')).toBe(`/library?kind=music&folder=${encodeURIComponent('Aurora/Singles')}`);
  expect(cellText(acquiredRow, 'queue-music-destination')).toBe('music/Aurora/Singles/02 - Woken.m4a');

  // Rows keep the track's own state vocabulary.
  expect(
    Array.from(groups[0].querySelectorAll('[data-testid="queue-music-row"]')).map((node) =>
      cellText(node, 'queue-music-state'),
    ),
  ).toEqual(['Fetching', 'Acquired', 'Failed']);
  expect(cellText(groups[0].querySelector('[data-state="failed"]'), 'queue-music-reason')).toContain(
    'no audio within 3s',
  );

  // The section header counts what exists, not merely what is on screen.
  expect(cellText(container, 'queue-music-count')).toBe('5 tracks');
  expect(cellText(container, 'queue-music-in-flight')).toBe('1 being fetched');
  expect(musicTotal()).toBe(5);
  expect(musicInFlight()).toBe(1);
  globalThis.fetch = realFetch;
});

test('music status pills filter the grouped rows', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;

  const pills = Array.from(
    container.querySelectorAll<HTMLButtonElement>('[data-testid="queue-music-filter-pill"]'),
  );
  expect(pills.map((pill) => pill.getAttribute('data-filter'))).toEqual(['all', 'active', 'acquired', 'failed']);
  expect(pills.map((pill) => pill.textContent)).toEqual(['All', 'Active', 'Acquired', 'Failed']);
  expect(pills[0].getAttribute('data-active')).toBe('true');

  // Failed: only the two failed rows, and only the groups that hold them.
  pills[3].click();
  flushSync(() => {});
  expect(rowTitles(container)).toEqual(['Missed One', 'Lone Single']);
  expect(collectionNodes(container).map((node) => node.getAttribute('data-watch-id'))).toEqual(['1', '']);

  // Acquired: the two finished rows.
  pills[2].click();
  flushSync(() => {});
  expect(rowTitles(container)).toEqual(['Woken', 'Midlane']);
  expect(collectionNodes(container).map((node) => node.getAttribute('data-watch-id'))).toEqual(['1', '2']);

  // Active: the one fetching row.
  pills[1].click();
  flushSync(() => {});
  expect(rowTitles(container)).toEqual(['Nomad']);
  expect(collectionNodes(container).map((node) => node.getAttribute('data-watch-id'))).toEqual(['1']);

  // All brings every row back.
  pills[0].click();
  flushSync(() => {});
  expect(rowTitles(container)).toHaveLength(5);
  expect(container.querySelector('[data-testid="queue-music-empty"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('retry posts the row key, the match key, or the watch id and refreshes the group', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;
  const retryPosts = () => posts.filter((post) => post.path === '/api/queue/music/retry');
  const musicGets = () => calls.filter((call) => call === '/api/queue/music').length;
  // The busy guard disables every music action while a retry is in flight;
  // the next click only lands once the refresh has re-enabled them.
  const retryControlsReady = () =>
    Array.from(
      container.querySelectorAll('[data-testid="queue-music-retry"], [data-testid="queue-music-retry-failed"]'),
    ).every((node) => !(node as HTMLButtonElement).disabled);

  // A failed single-track row retries by its in-memory key.
  const singles = collectionNodes(container).find((node) => node.getAttribute('data-watch-id') === '');
  singles.querySelector('[data-testid="queue-music-retry"]').click();
  await settleActions(() => retryPosts().length === 1 && retryControlsReady());
  expect(retryPosts()[0].body).toEqual({ key: 'single:youtube:abc' });

  // A failed row inside a collection retries by its watch_id and bare match_key.
  const deepCuts = collectionNodes(container).find((node) => node.getAttribute('data-watch-id') === '1');
  deepCuts.querySelector('[data-state="failed"] [data-testid="queue-music-retry"]').click();
  await settleActions(() => retryPosts().length === 2 && retryControlsReady());
  expect(retryPosts()[1].body).toEqual({ watch_id: 1, match_key: 'aurora|missed one' });

  // The group's Retry failed requeues every failed watch track at once.
  collectionNodes(container)
    .find((node) => node.getAttribute('data-watch-id') === '1')
    .querySelector('[data-testid="queue-music-retry-failed"]')
    .click();
  await settleActions(() => retryPosts().length === 3 && retryControlsReady());
  expect(retryPosts()[2].body).toEqual({ watch_id: 1 });

  // The finished manual collection has nothing failed to retry.
  const nightDrive = collectionNodes(container).find((node) => node.getAttribute('data-watch-id') === '2');
  expect(nightDrive.querySelector('[data-testid="queue-music-retry-failed"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('Clear done is a view-only operation, scoped per group or global', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;
  const clearPosts = () => posts.filter((post) => post.path === '/api/queue/music/clear');
  const clearControlsReady = () =>
    Array.from(
      container.querySelectorAll('[data-testid="queue-music-clear-all"], [data-testid="queue-music-clear-done"]'),
    ).every((node) => !(node as HTMLButtonElement).disabled);

  // The global button clears every settled row.
  const clearAll = container.querySelector('[data-testid="queue-music-clear-all"]') as HTMLButtonElement;
  expect(clearAll.textContent).toBe('Clear done');
  expect(clearAll.getAttribute('title')).toContain('Queue view only');
  clearAll.click();
  await settleActions(() => clearPosts().length === 1 && clearControlsReady());
  expect(clearPosts()[0].body).toEqual({});

  // A group's button scopes the clear to that collection only.
  collectionNodes(container)
    .find((node) => node.getAttribute('data-watch-id') === '2')
    .querySelector('[data-testid="queue-music-clear-done"]')
    .click();
  await settleActions(() => clearPosts().length === 2 && clearControlsReady());
  expect(clearPosts()[1].body).toEqual({ watch_id: 2 });

  // The single-track group has no per-group clear of its own; the global
  // button covers it, because a single job is not a collection.
  const singles = collectionNodes(container).find((node) => node.getAttribute('data-watch-id') === '');
  expect(singles.querySelector('[data-testid="queue-music-clear-done"]')).toBeNull();

  // The copy makes the view-only nature explicit: no files are deleted.
  expect(cellText(container, 'queue-music-note')).toContain('never deletes library files');
  globalThis.fetch = realFetch;
});

test('All suppresses the empty-torrent placeholder when only music is queued', async () => {
  globalThis.fetch = (path: string, options?: FetchOptions) => serve(path, options);
  resetMock();
  torrentRows = [];
  musicPayload = mixedMusicPayload();
  const rendered = render(QueuePage);
  await refreshFromRest();
  await settle(() => rendered.container.querySelector('[data-testid="queue-music-collection"]') !== null);
  const container = rendered.container;

  // The music queue leads the page: no apology above it in All.
  expect(container.querySelector('[data-testid="queue-empty"]')).toBeNull();
  expect(rowIds(container)).toEqual([]);
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeTruthy();

  // The Torrents tab still explains an empty list on its own.
  viewTab(container, 'torrents').click();
  flushSync(() => {});
  expect(container.querySelector('[data-testid="queue-empty"]')).toBeTruthy();
  expect(container.querySelector('[data-testid="queue-music-group"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('daemon controls stay on torrent rows; music rows offer only music actions', async () => {
  const rendered = await renderWithMusic();
  const container = rendered.container;

  // Torrents keep every daemon control and the list is unchanged by music.
  const torrentRow = container.querySelector('[data-testid="queue-row"][data-id="7"]') as HTMLElement;
  expect(torrentRow.querySelector('[data-testid="queue-pause"]')).toBeTruthy();
  expect(torrentRow.querySelector('[data-testid="delete-torrent"]')).toBeTruthy();
  expect(rowIds(container)).toEqual(['7', '8', '9', '10', '11']);

  // None of the daemon's controls are offered on a music row, because a
  // track has no daemon id to answer to: the group says so in words too.
  for (const node of container.querySelectorAll('[data-testid="queue-music-row"]')) {
    for (const testid of ['queue-pause', 'queue-resume', 'priority-up', 'priority-down', 'delete-torrent']) {
      expect(node.querySelector(`[data-testid="${testid}"]`)).toBeNull();
    }
  }
  expect(cellText(container, 'queue-music-note')).toContain('pause, priority and removal');

  // Clicking Open in Library navigates inside the SPA without full reload.
  const openLink = container.querySelector('[data-testid="queue-music-open-library"]') as HTMLAnchorElement;
  fireEvent.click(openLink);
  await flush();
  expect(currentPath()).toBe('/library');
  expect(route()?.params?.kind).toBe('music');
  globalThis.fetch = realFetch;
});

test('torrents group by show and movie, sort episodes in order, filter, and support collapse/group actions', async () => {
  globalThis.fetch = (path: string, options?: FetchOptions) => serve(path, options);
  resetMock();
  torrentRows = [
    {
      id: 101,
      infohash: 'm_s2e12',
      name: 'www.UIndex.org - The Mentalist S02E12 2008 1080p NF WEB-DL',
      progress: 100,
      status_code: 6,
      status: 'Seeding',
      rate_download: 0,
      rate_upload: 1000,
      eta: -1,
      total_size: 1_000_000_000,
      media_type: 'tv',
      tmdb_id: 116,
      year: 2008,
    },
    {
      id: 102,
      infohash: 'mov_1',
      name: 'Inception.2010.1080p.BluRay',
      progress: 50,
      status_code: 4,
      status: 'Downloading',
      rate_download: 500_000,
      rate_upload: 0,
      eta: 600,
      total_size: 2_000_000_000,
      media_type: 'movie',
      imdb_id: 'tt1375666',
      year: 2010,
    },
    {
      id: 103,
      infohash: 'm_s1e02',
      name: 'The+Mentalist+S01E02+2008+1080p+NF+WEB-DL',
      progress: 0,
      status_code: 0,
      status: 'Paused',
      rate_download: 0,
      rate_upload: 0,
      eta: -1,
      total_size: 800_000_000,
      media_type: 'tv',
      tmdb_id: 116,
      year: 2008,
    },
    {
      id: 104,
      infohash: 'm_s1e14',
      name: 'www.UIndex.org - The Mentalist S01E14 2008 1080p NF WEB-DL',
      progress: 100,
      status_code: 6,
      status: 'Seeding',
      rate_download: 0,
      rate_upload: 500,
      eta: -1,
      total_size: 900_000_000,
      media_type: 'tv',
      tmdb_id: 116,
      year: 2008,
    },
  ];
  const rendered = render(QueuePage);
  await refreshFromRest();
  await flush();

  // Scattered Mentalist episodes collapse into ONE show group alongside Inception.
  const groups = Array.from(rendered.container.querySelectorAll('[data-testid="queue-group"]'));
  expect(groups.length).toBe(2);
  expect(groups.map((g) => g.querySelector('[data-testid="queue-group-title"]')?.textContent?.trim())).toEqual([
    'The Mentalist',
    'Inception',
  ]);
  expect(groups[0].getAttribute('data-count')).toBe('3');
  expect(groups[1].getAttribute('data-count')).toBe('1');

  // Inside The Mentalist group, episodes are sorted S01E02 -> S01E14 -> S02E12 with episode chips.
  const mentalistRows = Array.from(groups[0].querySelectorAll('[data-testid="queue-row"]'));
  expect(mentalistRows.map((r) => r.getAttribute('data-id'))).toEqual(['103', '104', '101']);
  expect(
    mentalistRows.map((r) => r.querySelector('[data-testid="queue-episode-tag"]')?.textContent?.trim()),
  ).toEqual(['S01E02', 'S01E14', 'S02E12']);

  // Collapse all / Expand all toggles every group.
  const toggleBtn = rendered.container.querySelector<HTMLButtonElement>('[data-testid="queue-toggle-all"]');
  expect(toggleBtn?.textContent).toBe('Collapse all');
  toggleBtn?.click();
  flushSync(() => {});
  expect(groups.every((g) => !(g as HTMLDetailsElement).open)).toBe(true);
  expect(toggleBtn?.textContent).toBe('Expand all');
  toggleBtn?.click();
  flushSync(() => {});
  expect(groups.every((g) => (g as HTMLDetailsElement).open)).toBe(true);

  // Resume all on the group header resumes paused items inside that group.
  const resumeAll = groups[0].querySelector<HTMLButtonElement>('[data-testid="queue-group-resume-all"]');
  expect(resumeAll).toBeTruthy();
  resumeAll?.click();
  await settle(() => calls.includes('/api/queue/103/resume'));
  expect(calls.includes('/api/queue/103/resume')).toBe(true);

  // Search box filters by show/movie title.
  const search = rendered.container.querySelector<HTMLInputElement>('[data-testid="queue-search-input"]');
  await fireEvent.input(search, { target: { value: 'inception' } });
  flushSync(() => {});
  const filteredGroups = Array.from(rendered.container.querySelectorAll('[data-testid="queue-group"]'));
  expect(filteredGroups.length).toBe(1);
  expect(filteredGroups[0].querySelector('[data-testid="queue-group-title"]')?.textContent?.trim()).toBe('Inception');

  globalThis.fetch = realFetch;
});
