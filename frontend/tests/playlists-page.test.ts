// Watched playlists as cards: source, interval, completion, and the three
// actions a watch has (check now, freeze/resume, forget).  A disabled watch
// reads as frozen, and an empty list points at the Music section that can
// produce one.
import { fireEvent, render } from '@testing-library/svelte';
import { expect, test } from 'vitest';
import PlaylistsPage from '../src/components/PlaylistsPage.svelte';
import { currentPath, route, setLocation } from '../src/lib/router.svelte';
import { invalidate, isLoaded, refresh, watches } from '../src/lib/stores/playlists.svelte';
import { answerConfirmation, clearToasts, confirmation, toasts } from '../src/lib/stores/ui.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
  window: Window & typeof globalThis;
};

const realFetch = globalThis.fetch;

// Svelte schedules re-runs in microtasks; awaiting lets them settle.
const flush = async () => await null;
const settle = async (done: () => boolean, tries = 24): Promise<void> => {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    if (done()) return;
    await flush();
  }
};

const respond = (payload: unknown) => ({
  ok: true,
  status: 200,
  statusText: 'OK',
  text: async () => JSON.stringify(payload),
});

const SPOTIFY_LINK = 'https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M';

function watchRow(over: Record<string, unknown> = {}) {
  return {
    id: 7,
    source: 'spotify',
    kind: 'playlist',
    ref: '37i9dQZF1DXcBWIGoYBM5M',
    url: SPOTIFY_LINK,
    name: 'Weekly Mix',
    cover: '',
    interval_minutes: 1440,
    enabled: 1,
    last_checked_at: Math.floor(Date.now() / 1000) - 3600,
    track_count: 50,
    done: 48,
    failed: 2,
    pending: 0,
    playlist_file: 'Weekly Mix.m3u',
    ...over,
  };
}

const defaultSweepBody = () => ({
  watch: watchRow({ done: 50 }),
  sweep: {
    watch_id: 7,
    name: 'Weekly Mix',
    checked_at: Math.floor(Date.now() / 1000),
    downloaded: ['Fresh One', 'Fresh Two'],
    reused: ['Weekly Mix'],
    failed: [{ title: 'Odd One', reason: 'no audio within 3s of the expected 3:30' }],
    pruned: ['Dropped Track'],
    complete: true,
    error: '',
    backfill: false,
  },
});
let sweepBody: Record<string, unknown> = defaultSweepBody();

let calls: string[] = [];
let bodies: Record<string, unknown>[] = [];
let listBody: unknown[] = [];
let addStatus = { ok: true, detail: '', status: 201 };

// Optional gates: a held list read keeps the initial skeleton on screen, and
// a held check response keeps the card's busy state observable. Both are
// released by the test that installed them.
interface Gate {
  promise: Promise<void>;
  release: () => void;
}
let listHold: Gate | null = null;
let checkHold: Gate | null = null;

function makeGate(): Gate {
  let release!: () => void;
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

function serve(): void {
  calls = [];
  bodies = [];
  listBody = [watchRow()];
  sweepBody = defaultSweepBody();
  addStatus = { ok: true, detail: '', status: 201 };
  listHold = null;
  checkHold = null;
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    calls.push(path);
    bodies.push(JSON.parse(String(options?.body ?? '{}')) as Record<string, unknown>);
    const [bare] = path.split('?');
    const method = String(options?.method ?? 'GET').toUpperCase();
    if (bare === '/api/playlists') {
      if (method === 'POST') {
        if (!addStatus.ok) {
          return {
            ok: false,
            status: addStatus.status,
            statusText: 'Conflict',
            text: async () => JSON.stringify({ detail: addStatus.detail }),
          };
        }
        return respond({ status: 'watching', watch: listBody[0] });
      }
      if (listHold) {
        const held = listHold;
        return {
          ok: true,
          status: 200,
          statusText: 'OK',
          text: () => held.promise.then(() => JSON.stringify(listBody)),
        };
      }
      return respond(listBody);
    }
    if (bare === '/api/playlists/7/check') {
      if (checkHold) {
        const held = checkHold;
        return {
          ok: true,
          status: 200,
          statusText: 'OK',
          text: () => held.promise.then(() => JSON.stringify(sweepBody)),
        };
      }
      return respond(sweepBody);
    }
    if (bare === '/api/playlists/7/toggle') {
      return respond({ status: 'frozen', watch: watchRow({ enabled: 0 }) });
    }
    if (bare === '/api/playlists/7') return respond({ status: 'forgotten', id: 7, name: 'Weekly Mix' });
    if (bare === '/api/music/trending') return respond({ tracks: [], errors: {} });
    if (bare === '/api/music/playlists') return respond({ playlists: [], errors: {} });
    if (bare === '/api/playlists/8/toggle') return respond({ status: 'ok', watch: watchRow({ id: 8 }) });
    throw new Error(`unmocked ${method} ${bare}`);
  };
}

const card = (container: HTMLElement, id: string | number): HTMLElement =>
  container.querySelector(`[data-testid="watch-card"][data-watch-id="${id}"]`) as HTMLElement;
const text = (scope: HTMLElement, testid: string): string =>
  (scope.querySelector(`[data-testid="${testid}"]`)?.textContent ?? '').trim();

test('a watch card shows its source, interval, and completion', async () => {
  serve();
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  const first = card(rendered.container, 7);
  expect(text(first, 'watch-source')).toBe('spotify');
  expect(text(first, 'watch-interval')).toBe('every 1 day');
  expect(text(first, 'watch-title')).toBe('Weekly Mix');
  expect(text(first, 'watch-progress-text')).toBe('48 / 50');
  expect(first.querySelector('[data-testid="watch-progress"]')?.getAttribute('aria-valuenow')).toBe('48');
  expect(text(first, 'watch-failed')).toBe('2 failed');
  // The last check is shown as a relative age, never as a raw timestamp.
  expect(text(first, 'watch-checked')).toBe('checked 60 min ago');
  expect(text(first, 'watch-tracking')).toBe('Tracking');
  // A cover-less playlist falls back to initials instead of a broken image.
  expect(first.querySelector('[data-testid="watch-cover-fallback"]')?.getAttribute('aria-label')).toBe(
    'No artwork for Weekly Mix',
  );
  globalThis.fetch = realFetch;
});

test('a frozen watch and a never-checked watch say what they are', async () => {
  serve();
  listBody = [watchRow({ id: 8, name: 'Frozen Mix', enabled: 0, last_checked_at: null, failed: 0 })];
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  const frozen = card(rendered.container, 8);
  expect(frozen.getAttribute('data-enabled')).toBe('false');
  expect(text(frozen, 'watch-frozen')).toBe('Frozen');
  expect(frozen.querySelector('[data-testid="watch-tracking"]')).toBeNull();
  expect(text(frozen, 'watch-checked')).toBe('checked never');
  // A watch with no failures hides the failed count rather than showing zero.
  expect(frozen.querySelector('[data-testid="watch-failed"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('an empty list points at the section that can create a watch', async () => {
  serve();
  listBody = [];
  // A watch list that lost its last row must not keep the old card on screen.
  await refresh();
  setLocation('/playlists', '');
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded());

  expect(rendered.container.querySelector('[data-testid="watch-grid"]')).toBeNull();
  const empty = rendered.container.querySelector('[data-testid="no-watches"]');
  expect(empty?.textContent).toContain('No playlist watches yet');
  expect(empty?.textContent).toContain('Music');

  fireEvent.click(empty?.querySelector('button'));
  await settle(() => route()?.view === 'music');
  expect(route()?.view).toBe('music');
  expect(currentPath()).toBe('/music');
  globalThis.fetch = realFetch;
});

test('pasting a link with an interval chip posts that interval', async () => {
  serve();
  listBody = [];
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded());

  const chips = rendered.container.querySelectorAll('[data-testid="interval-choice"]');
  const daily = Array.from(chips).find((chip) => chip.textContent?.includes('1 day')) as HTMLElement;
  fireEvent.click(daily);
  expect(daily.getAttribute('aria-pressed')).toBe('true');

  const field = rendered.container.querySelector('[data-testid="watch-link-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  fireEvent.click(rendered.container.querySelector('[data-testid="watch-add-button"]'));
  await settle(() => bodies.some((body) => body.url === SPOTIFY_LINK));

  const posted = bodies.find((body) => body.url === SPOTIFY_LINK) ?? {};
  expect(posted.interval_minutes).toBe(1440);
  globalThis.fetch = realFetch;
});

test('a duplicate link surfaces the existing watch instead of a second row', async () => {
  serve();
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);
  clearToasts();

  addStatus = { ok: false, detail: 'already watched: Weekly Mix', status: 409 };
  const field = rendered.container.querySelector('[data-testid="watch-link-input"]');
  await fireEvent.input(field, { target: { value: SPOTIFY_LINK } });
  fireEvent.click(rendered.container.querySelector('[data-testid="watch-add-button"]'));
  await settle(() => toasts().length > 0);

  expect(toasts().at(-1)?.kind).toBe('error');
  expect(toasts().at(-1)?.message).toContain('already watched');
  // The list is re-read, so the existing watch is the one on screen.
  expect(watches().length).toBe(1);
  globalThis.fetch = realFetch;
});

test('Check now starts a non-blocking check by default and still formats inline sweeps when returned', async () => {
  serve();
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);
  clearToasts();

  fireEvent.click(card(rendered.container, 7).querySelector('[data-testid="watch-check"]'));
  await settle(() => toasts().length > 0);

  // Default UI check starts non-blocking without ?wait=true, while still
  // formatting a sweep summary when a server returns one.
  expect(calls.includes('/api/playlists/7/check')).toBe(true);
  const sweepLine = text(rendered.container, 'last-sweep').replace(/\s+/g, ' ');
  expect(sweepLine).toBe('Last check: 2 downloaded · 1 moved to the music trash');
  expect(toasts().at(-1)?.message).toBe('Weekly Mix: 2 new, 1 retired, 1 failed');

  // Non-blocking { status: 'checking', watch } response notifies clearly.
  sweepBody = { status: 'checking', watch: watchRow() } as never;
  clearToasts();
  fireEvent.click(card(rendered.container, 7).querySelector('[data-testid="watch-check"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.message).toContain('Checking Weekly Mix');
  globalThis.fetch = realFetch;
});

test('forgetting a watch asks first, then removes it', async () => {
  serve();
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  fireEvent.click(card(rendered.container, 7).querySelector('[data-testid="watch-forget"]'));
  await settle(() => confirmation() !== null);
  expect(confirmation()?.id).toBe('forget-7');
  expect(confirmation()?.kind).toBe('danger');
  expect(confirmation()?.message).toContain('Stop watching Weekly Mix');
  expect(calls.some((path) => path === '/api/playlists/7')).toBe(false);

  answerConfirmation(true);
  await settle(() => calls.some((path) => path === '/api/playlists/7'));
  expect(confirmation()).toBeNull();
  expect(calls.some((path) => path === '/api/playlists/7')).toBe(true);
  invalidate();
  globalThis.fetch = realFetch;
});

test('the initial list load shows skeletons instead of the empty state', async () => {
  serve();
  listHold = makeGate();
  const held = listHold;
  invalidate();
  const rendered = render(PlaylistsPage);
  // While the first list read is in flight the skeletons stand in for the
  // cards; the empty state must not flash before the data arrives.
  await settle(() => rendered.container.querySelector('[data-testid="playlists-loading"]') !== null);
  expect(rendered.container.querySelector('[data-testid="no-watches"]')).toBeNull();
  expect(rendered.container.querySelector('[data-testid="watch-grid"]')).toBeNull();

  held.release();
  listHold = null;
  await settle(() => isLoaded() && watches().length === 1);
  expect(rendered.container.querySelector('[data-testid="playlists-loading"]')).toBeNull();
  expect(card(rendered.container, 7)).toBeTruthy();
  globalThis.fetch = realFetch;
});

test('a frozen watch disables Check now', async () => {
  serve();
  listBody = [watchRow({ enabled: 0 })];
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  const frozen = card(rendered.container, 7);
  const check = frozen.querySelector('[data-testid="watch-check"]') as HTMLButtonElement;
  expect(check.disabled).toBe(true);
  fireEvent.click(check);
  await flush();
  // A disabled button that is clicked anyway must not schedule a check.
  expect(calls.some((path) => path.split('?')[0] === '/api/playlists/7/check')).toBe(false);
  globalThis.fetch = realFetch;
});

test('an in-flight action shows a busy indicator and locks the card', async () => {
  serve();
  checkHold = makeGate();
  const held = checkHold;
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  fireEvent.click(card(rendered.container, 7).querySelector('[data-testid="watch-check"]'));
  await settle(() => card(rendered.container, 7).querySelector('[data-testid="watch-busy"]') !== null);
  const busyCard = card(rendered.container, 7);
  expect(busyCard.getAttribute('data-busy')).toBe('true');
  const check = busyCard.querySelector('[data-testid="watch-check"]') as HTMLButtonElement;
  expect(check.disabled).toBe(true);
  expect(check.textContent).toContain('Checking');
  expect((busyCard.querySelector('[data-testid="watch-toggle"]') as HTMLButtonElement).disabled).toBe(true);
  expect((busyCard.querySelector('[data-testid="watch-forget"]') as HTMLButtonElement).disabled).toBe(true);

  held.release();
  checkHold = null;
  await settle(() => card(rendered.container, 7).querySelector('[data-testid="watch-busy"]') === null);
  expect(card(rendered.container, 7).getAttribute('data-busy')).toBe('false');
  expect((card(rendered.container, 7).querySelector('[data-testid="watch-check"]') as HTMLButtonElement).disabled).toBe(
    false,
  );
  globalThis.fetch = realFetch;
});

test('a card links to its library folder and hides the link without one', async () => {
  serve();
  listBody = [watchRow({ folder: 'Weekly Mix' })];
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);

  const link = card(rendered.container, 7).querySelector(
    '[data-testid="watch-open-library"]',
  ) as HTMLAnchorElement | null;
  expect(link).toBeTruthy();
  expect(link?.getAttribute('href')).toBe('/library?kind=music&folder=Weekly%20Mix');
  fireEvent.click(link as HTMLElement);
  await settle(() => route()?.view === 'library');
  expect(route()?.view).toBe('library');
  expect(route()?.params?.kind).toBe('music');
  expect(route()?.params?.folder).toBe('Weekly Mix');

  // A watch that reports no folder has no library location: no dead link.
  listBody = [watchRow({ id: 9, folder: '' })];
  invalidate();
  await refresh();
  await settle(() => watches().length === 1 && watches()[0].id === 9);
  expect(card(rendered.container, 9).querySelector('[data-testid="watch-open-library"]')).toBeNull();
  globalThis.fetch = realFetch;
});
