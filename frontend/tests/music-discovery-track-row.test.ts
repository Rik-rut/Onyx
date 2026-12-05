// The shared Spotify-style discovery track row: #, its own cover art with an
// initials fallback, title/artist, Album, Time (hidden at zero), and inline
// Preview + Download (or an In Library pill) that forwards cover and album_id.
import { fireEvent, render } from '@testing-library/svelte';
import { expect, test } from 'vitest';
import MusicDiscoveryTrackRow from '../src/components/MusicDiscoveryTrackRow.svelte';
import type { MusicTrackRow } from '../src/lib/api';
import { clearToasts, toasts } from '../src/lib/stores/ui.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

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

const TRACK: MusicTrackRow = {
  source: 'deezer',
  source_id: 'T1',
  artist: 'Aurora',
  album: 'Singles',
  title: 'Woken',
  track_number: 1,
  duration_ms: 210_000,
  cover: 'https://cd.al/woken.jpg',
  order: 1,
  media_type: 'music',
  album_id: 'ALB9',
};

interface Call {
  path: string;
  body?: Record<string, unknown>;
}

let calls: Call[] = [];
let trackResult: Record<string, unknown> = { status: 'downloaded', path: 'music/Woken.m4a' };
let previewResult: Record<string, unknown> = {
  status: 'ready',
  url: '/api/music/preview/clip/preview-T1.webm',
  seconds: 30,
};

function serve(): void {
  calls = [];
  trackResult = { status: 'downloaded', path: 'music/Woken.m4a' };
  previewResult = {
    status: 'ready',
    url: '/api/music/preview/clip/preview-T1.webm',
    seconds: 30,
  };
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    const body = options?.body ? (JSON.parse(String(options.body)) as Record<string, unknown>) : undefined;
    calls.push({ path, body });
    const [bare] = path.split('?');
    if (bare === '/api/music/track') return respond(trackResult);
    if (bare === '/api/music/preview') return respond(previewResult);
    throw new Error(`unmocked ${bare}`);
  };
}

// The row is a <tr>: it mounts inside a real table so the markup stays valid.
function mountRow(props: { track: MusicTrackRow; index: number; owned?: boolean }) {
  const table = document.createElement('table');
  const body = document.createElement('tbody');
  table.appendChild(body);
  return render(MusicDiscoveryTrackRow, { props, target: body });
}

test('the row renders number, art, title, artist, album and time', async () => {
  serve();
  const rendered = mountRow({ track: TRACK, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  expect(row.getAttribute('data-source')).toBe('deezer');
  expect(row.querySelector('[data-testid="discovery-track-number"]')?.textContent?.trim()).toBe('1');
  expect(row.querySelector('[data-testid="discovery-track-title"]')?.textContent?.trim()).toBe('Woken');
  expect(row.querySelector('[data-testid="discovery-track-artist"]')?.textContent?.trim()).toBe('Aurora');
  expect(row.querySelector('[data-testid="discovery-track-album"]')?.textContent?.trim()).toBe('Singles');
  expect(row.querySelector('[data-testid="discovery-track-time"]')?.textContent?.trim()).toBe('3:30');
  const cover = row.querySelector('[data-testid="discovery-track-cover"]') as HTMLImageElement;
  expect(cover.getAttribute('src')).toBe('https://cd.al/woken.jpg');
  expect(row.querySelector('[data-testid="discovery-track-cover-fallback"]')).toBeNull();
  expect(row.querySelector('[data-testid="discovery-track-download"]')).not.toBeNull();
  expect(row.querySelector('[data-testid="discovery-track-in-library"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('a row without art falls back to its own initials, never another track\'s', async () => {
  serve();
  const rendered = mountRow({
    track: { ...TRACK, cover: '', title: 'O Holy Child', order: 2 },
    index: 2,
  });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  expect(row.querySelector('[data-testid="discovery-track-cover"]')).toBeNull();
  const fallback = row.querySelector('[data-testid="discovery-track-cover-fallback"]') as HTMLElement;
  expect(fallback.textContent?.trim()).toBe('OH');
  expect(fallback.getAttribute('aria-label')).toBe('No artwork for O Holy Child');
  expect(row.querySelector('[data-testid="discovery-track-number"]')?.textContent?.trim()).toBe('2');
  globalThis.fetch = realFetch;
});

test('a broken cover image degrades to the same initials fallback', async () => {
  serve();
  const rendered = mountRow({ track: TRACK, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  fireEvent.error(row.querySelector('[data-testid="discovery-track-cover"]'));
  await flush();
  expect(row.querySelector('[data-testid="discovery-track-cover"]')).toBeNull();
  expect(row.querySelector('[data-testid="discovery-track-cover-fallback"]')?.textContent?.trim()).toBe('W');
  globalThis.fetch = realFetch;
});

test('the time cell is hidden when duration_ms is zero', async () => {
  serve();
  const rendered = mountRow({ track: { ...TRACK, duration_ms: 0 }, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  expect(row.querySelector('[data-testid="discovery-track-time"]')?.textContent?.trim()).toBe('');
  globalThis.fetch = realFetch;
});

test('download forwards the row\'s cover and album_id, then shows In Library', async () => {
  serve();
  clearToasts();
  const rendered = mountRow({ track: TRACK, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  fireEvent.click(row.querySelector('[data-testid="discovery-track-download"]'));
  await settle(() => calls.some((call) => call.path === '/api/music/track'));

  const download = calls.find((call) => call.path === '/api/music/track');
  expect(download?.body).toMatchObject({
    artist: 'Aurora',
    title: 'Woken',
    album: 'Singles',
    source: 'deezer',
    source_id: 'T1',
    cover: 'https://cd.al/woken.jpg',
    album_id: 'ALB9',
  });
  await settle(() => row.querySelector('[data-testid="discovery-track-in-library"]') !== null);
  expect(row.querySelector('[data-testid="discovery-track-download"]')).toBeNull();
  expect(toasts().at(-1)?.kind).toBe('info');
  globalThis.fetch = realFetch;
});

test('an owned track shows the In Library pill instead of Download', async () => {
  serve();
  const rendered = mountRow({ track: TRACK, index: 1, owned: true });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  expect(row.querySelector('[data-testid="discovery-track-download"]')).toBeNull();
  expect(row.querySelector('[data-testid="discovery-track-in-library"]')?.textContent?.trim()).toBe('In Library');
  globalThis.fetch = realFetch;
});

test('a failed download reports on the toast and leaves the button usable', async () => {
  serve();
  trackResult = { status: 'failed', reason: 'no audio within 3s of the expected 3:30' };
  clearToasts();
  const rendered = mountRow({ track: TRACK, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  fireEvent.click(row.querySelector('[data-testid="discovery-track-download"]'));
  await settle(() => toasts().length > 0);
  expect(toasts().at(-1)?.kind).toBe('error');
  expect(toasts().at(-1)?.message).toContain('no audio within 3s');
  expect(row.querySelector('[data-testid="discovery-track-download"]')).not.toBeNull();
  expect(row.querySelector('[data-testid="discovery-track-in-library"]')).toBeNull();
  globalThis.fetch = realFetch;
});

test('preview plays the clip inline', async () => {
  serve();
  const rendered = mountRow({ track: TRACK, index: 1 });
  const row = rendered.container.querySelector('[data-testid="discovery-track-row"]') as HTMLElement;
  fireEvent.click(row.querySelector('[data-testid="discovery-track-preview"]'));
  await settle(() => row.querySelector('[data-testid="discovery-track-audio"]') !== null);
  const audio = row.querySelector('[data-testid="discovery-track-audio"]') as HTMLAudioElement;
  expect(audio.getAttribute('src')).toBe('/api/music/preview/clip/preview-T1.webm');
  globalThis.fetch = realFetch;
});
