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

const sweepBody = {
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
};

let calls: string[] = [];
let bodies: Record<string, unknown>[] = [];
let listBody: unknown[] = [];
let addStatus = { ok: true, detail: '', status: 201 };

function serve(): void {
  calls = [];
  bodies = [];
  listBody = [watchRow()];
  addStatus = { ok: true, detail: '', status: 201 };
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
      return respond(listBody);
    }
    if (bare === '/api/playlists/7/check') return respond(sweepBody);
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

test('Check now reports what the sweep did', async () => {
  serve();
  await refresh();
  const rendered = render(PlaylistsPage);
  await settle(() => isLoaded() && watches().length === 1);
  clearToasts();

  fireEvent.click(card(rendered.container, 7).querySelector('[data-testid="watch-check"]'));
  await settle(() => toasts().length > 0);

  expect(calls.some((path) => path === '/api/playlists/7/check')).toBe(true);
  // The counts come from the sweep the server just ran, not a guess.
  // Whitespace is normalized: the template breaks the sentence across lines.
  const sweepLine = text(rendered.container, 'last-sweep').replace(/\s+/g, ' ');
  expect(sweepLine).toBe('Last check: 2 downloaded · 1 moved to the music trash');
  expect(toasts().at(-1)?.message).toBe('Weekly Mix: 2 new, 1 retired, 1 failed');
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
