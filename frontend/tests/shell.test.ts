import { expect, test } from 'vitest';
import { render } from '@testing-library/svelte';
import AppShell from '../src/components/AppShell.svelte';
import { currentPath, navigate, route, routeSettled, setLocation } from '../src/lib/router.svelte';
import { refresh } from '../src/lib/stores/library.svelte';
import { authSettled } from '../src/lib/stores/auth.svelte';
import { acceptMessage, backendDown, refreshFromRest, retryDelayMs } from '../src/lib/stores/queue.svelte';
import { setSidebarCollapsed, sidebarCollapsed } from '../src/lib/stores/ui.svelte';
import { authenticatedFetch } from './auth';

// Svelte schedules dirty reactions in microtasks; awaiting one microtask lets
// the queued re-runs flush before the DOM is asserted.
declare const globalThis: {
  fetch: (path: string) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
  window: {
    history: {
      pushState: (state: Record<string, never>, title: string, target: string) => void;
    };
  };
  localStorage?: {
    getItem: (key: string) => string | null;
    setItem: (key: string, value: string) => void;
  };
};

// The shell renders after the auth status fetch settles (fetch -> text ->
// parse -> state); route changes settle on the router's own signal. Both are
// real signals, not guessed delays.
const shellReady = () => authSettled();

const realFetch = globalThis.fetch;

// AppShell fetches /api/auth/status on mount; default to an authenticated
// session so these shell tests keep rendering the dashboard.
const defaultFetch = authenticatedFetch(realFetch);
globalThis.fetch = defaultFetch;

// jsdom's WebSocket shim rejects asynchronously for real ws:// endpoints;
// these shell tests exercise REST-only rendering and the transfer strip.
globalThis.WebSocket = null as unknown as typeof WebSocket;

test('a reload of a deep link resolves the same view', async () => {
  // The jsdom environment starts at '/', then History-API moves the location.
  globalThis.window.history.pushState({}, '', '/queue');
  const rendered = render(AppShell);
  await shellReady();
  expect(rendered.container.querySelector('[data-testid="view-label"]').textContent).toBe('Queue');
  expect(rendered.container.querySelector('[data-nav="/queue"]').getAttribute('aria-current')).toBe('page');
});

test('aria-current follows the active route', async () => {
  const rendered = render(AppShell);
  await shellReady();
  const toLibrary = routeSettled();
  setLocation('/library', '');
  await toLibrary;
  expect(rendered.container.querySelector('[data-nav="/library"]').getAttribute('aria-current')).toBe('page');
  expect(rendered.container.querySelector('[data-nav="/queue"]').hasAttribute('aria-current')).toBe(false);
  const toMovies = routeSettled();
  navigate('/movies');
  await toMovies;
  expect(rendered.container.querySelector('[data-nav="/movies"]').getAttribute('aria-current')).toBe('page');
  expect(rendered.container.querySelector('[data-testid="view-label"]').textContent).toBe('Movies');
});

test('Music is a Browse destination with its own route', async () => {
  const rendered = render(AppShell);
  await shellReady();
  const browse = rendered.container.querySelector('[data-section="browse"]');
  const music = browse.querySelector('[data-testid="nav-music"]');
  expect(music.getAttribute('href')).toBe('/music');
  expect(music.textContent).toContain('Music');
  // My Media is Library / Monitored / Queue only: downloaded music is
  // Library content, not its own rail entry, and a playlist is watched
  // rather than tracked like an episode, so it never joins the group either.
  const media = rendered.container.querySelector('[data-section="media"]');
  const watched = Array.from(media.querySelectorAll('[data-nav]')).map((node) =>
    node.getAttribute('data-nav'),
  );
  expect(watched).toEqual(['/library', '/monitored', '/queue']);

  const toMusic = routeSettled();
  music.click();
  await toMusic;
  expect(music.getAttribute('aria-current')).toBe('page');
  expect(rendered.container.querySelector('[data-testid="view-label"]')?.textContent).toBe('Music');
});

test('collapse toggle persists the preference', async () => {
  const written: Record<string, string> = {};
  globalThis.localStorage = {
    getItem: (key: string) => written[key],
    setItem: (key: string, value: string) => void (written[key] = value),
  } as typeof globalThis.localStorage;
  expect(sidebarCollapsed()).toBe(false);
  const rendered = render(AppShell);
  await shellReady();
  const toggle = rendered.container.querySelector('[data-testid="sidebar-collapse-toggle"]');
  expect(toggle.getAttribute('title')).toContain('icon rail');
  toggle.click();
  await null;
  expect(sidebarCollapsed()).toBe(true);
  expect(written['onyx.sidebar-collapsed']).toBe('true');
  // Rail mode: icons only, labels become screen-reader text.
  expect(rendered.container.querySelector('[data-nav="/library"] span.sr-only')).toBeTruthy();
});

test('footer shows live transfer rates without a refresh', async () => {
  acceptMessage(JSON.stringify({
    timestamp: 1_700_000_000,
    torrents: [
      { rate_download: 250, rate_upload: 0 },
      { rate_download: 0, rate_upload: 40 },
    ],
  }));
  const rendered = render(AppShell);
  await shellReady();
  expect(rendered.container.querySelector('[data-testid="transfer-download"]')?.textContent).toContain('250 B/s');
  expect(rendered.container.querySelector('[data-testid="transfer-upload"]')?.textContent).toContain('40 B/s');
  // No browser WebSocket in this environment: the footer reports the REST
  // fallback while still showing live rates from the accepted message.
  expect(rendered.container.querySelector('[data-testid="connection-dot"]')?.getAttribute('data-connected')).toBe('false');
});

test('the Queue badge sums active torrents with in-flight music', async () => {
  // The badge counts everything still in motion: the daemon's working list
  // plus the music fetches that are actively running. Settled music rows
  // (acquired, failed, skipped) never inflate it.
  acceptMessage(JSON.stringify({
    timestamp: 1_700_000_000,
    torrents: [
      { rate_download: 250, rate_upload: 0 },
      { rate_download: 0, rate_upload: 40 },
      { rate_download: 10, rate_upload: 0 },
    ],
    music: [{ key: '1:T1' }, { key: '1:T2' }],
    music_in_flight: 2,
  }));
  const rendered = render(AppShell);
  await shellReady();
  const badge = rendered.container.querySelector('[data-testid="queue-count"]');
  expect(badge.textContent.trim()).toBe('5');
  expect(badge.getAttribute('aria-label')).toBe('Queue: 5');
  // With nothing in flight the badge is the plain torrent count again.
  acceptMessage(JSON.stringify({
    timestamp: 1_700_000_001,
    torrents: [
      { rate_download: 250, rate_upload: 0 },
      { rate_download: 0, rate_upload: 40 },
      { rate_download: 10, rate_upload: 0 },
    ],
    music: [],
    music_in_flight: 0,
  }));
  await null;
  expect(rendered.container.querySelector('[data-testid="queue-count"]').textContent.trim()).toBe('3');
});

test('a dead backend raises the stale-data banner and grows the backoff', async () => {
  globalThis.fetch = authenticatedFetch(() => ({
    ok: false,
    status: 503,
    statusText: 'down',
    text: async () => '',
  }));
  await refreshFromRest();
  await refreshFromRest();
  await refreshFromRest();
  expect(backendDown()).toBe(true);
  expect(retryDelayMs()).toBe(8000);
  const rendered = render(AppShell);
  await shellReady();
  const banner = rendered.container.querySelector('[data-testid="backend-banner"]');
  expect(banner).toBeTruthy();
  expect(banner.textContent).toContain('stale');
  globalThis.fetch = defaultFetch;
});

test('My Media carries no Music entry; the collection stays a Library filter', async () => {
  const tracks: Array<Record<string, unknown>> = [
    {
      name: 'Aurora - Singles',
      title: 'Woken',
      artist: 'Aurora',
      album: 'Singles',
      track_number: 1,
      year: null,
      path: 'Aurora/Singles/01 - Woken.m4a',
      file_count: 1,
      size_mb: 1.2,
      primary_ext: 'm4a',
      media_type: 'music',
      seeding: false,
      poster: '',
      cover: '',
      watch_id: 1,
      watch_name: 'Deep Cuts',
      source: 'spotify',
      source_id: 'T1',
      duration_ms: 210_000,
    },
  ];
  globalThis.fetch = (path: string, options?: unknown) => {
    if (path.startsWith('/api/library')) {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () =>
          JSON.stringify({ movies: [], shows: [], music: tracks, sync: {}, syncing: false }),
      };
    }
    return defaultFetch(path, options);
  };
  await refresh();
  const rendered = render(AppShell);
  await shellReady();

  // Downloaded music is Library content: even with tracks filed, the rail
  // does not grow its own Music entry, and the Library view is where those
  // tracks are listed.
  const media = rendered.container.querySelector('[data-section="media"]');
  const watched = Array.from(media.querySelectorAll('[data-nav]')).map((node) =>
    node.getAttribute('data-nav'),
  );
  expect(watched).toEqual(['/library', '/monitored', '/queue']);
  expect(media.querySelector('[data-testid="nav-library-kind-music"]')).toBeNull();

  // The old address still lands: a saved /library?kind=music bookmark opens
  // the Library view with the music filter applied.
  const toCollection = routeSettled();
  navigate('/library?kind=music');
  await toCollection;
  expect(currentPath()).toBe('/library');
  expect(route()?.params?.kind).toBe('music');
  expect(rendered.container.querySelector('[data-testid="view-label"]')?.textContent).toBe('Library');
  expect(rendered.container.querySelector('[data-nav="/library"]')?.hasAttribute('aria-current')).toBe(true);

  globalThis.fetch = defaultFetch;
});
