import { expect, test } from 'vitest';
import { render } from '@testing-library/svelte';
import { flushSync } from 'svelte';
import AnimeDetailPage from '../src/components/AnimeDetailPage.svelte';
import { setLocation } from '../src/lib/router.svelte';

declare const globalThis: {
  fetch: (path: string, options?: Record<string, unknown>) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;
const settle = async () => {
  for (let i = 0; i < 20; i += 1) await null;
};

const seriesPayload = {
  id: 154587,
  anilist_id: 154587,
  title: "Frieren: Beyond Journey's End",
  romaji_title: 'Sousou no Frieren',
  native_title: '葬送のフリーレン',
  year: 2023,
  rating: 9.1,
  format: 'TV',
  status: 'FINISHED',
  episodes: 2,
  duration: 24,
  genres: ['Adventure', 'Fantasy'],
  poster: '',
  banner: '',
  studios: ['Madhouse'],
  overview: 'An elf mage sets out on a journey.',
  media_type: 'tv',
  episodes_list: [
    { episode_number: 1, name: 'Episode 1', air_date: '2023-09-29', available: true },
    { episode_number: 2, name: 'Episode 2', air_date: '2023-10-06', available: false },
  ],
  episodes_count: 2,
  in_library: true,
  library_status: 'partial',
  monitored: false,
  available_seasons: { '1': [1] },
  similar: [{ id: 101, anilist_id: 101, title: 'Violet Evergarden', poster: '', year: 2018 }],
};

const moviePayload = {
  ...seriesPayload,
  id: 21519,
  anilist_id: 21519,
  title: 'Your Name.',
  romaji_title: 'Kimi no Na wa.',
  format: 'MOVIE',
  media_type: 'movie',
  episodes_list: [],
  episodes_count: 1,
  in_library: false,
  library_status: null,
};

test('anime series renders episodes, searches anime releases, and monitors via TVMaze', async () => {
  const calls: string[] = [];
  globalThis.fetch = (path: string) => {
    calls.push(path);
    if (path === '/api/anime/154587/details') {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(seriesPayload) };
    }
    if (path.startsWith('/api/releases/tv')) {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () =>
          JSON.stringify([
            {
              indexer: 'nyaa',
              title: 'Sousou no Frieren - 02 [1080p]',
              infohash: 'a'.repeat(40),
              magnet: 'magnet:?xt=urn:btih:' + 'a'.repeat(40),
              seeds: 80,
              peers: 10,
              size_bytes: 500_000_000,
              resolution: '1080p',
              score: 900,
              is_pack: false,
              season_label: 'EP002',
            },
          ]),
      };
    }
    if (path.startsWith('/api/search/tv')) {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () => JSON.stringify([{ id: 777, title: "Frieren: Beyond Journey's End" }]),
      };
    }
    if (path === '/api/series/monitor') {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify({ id: 5, status: 'monitored' }) };
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/anime/154587', '');
  const rendered = render(AnimeDetailPage);
  await settle();

  expect(rendered.container.querySelector('[data-testid="anime-title"]')?.textContent?.trim()).toBe(
    "Frieren: Beyond Journey's End",
  );
  const epRows = rendered.container.querySelectorAll('[data-testid="anime-episode-row"]');
  expect(epRows).toHaveLength(2);

  // Episode Releases passes anime=true and alt_title
  const ep2Btn = epRows[1].querySelector('[data-testid="anime-episode-releases"]') as HTMLElement;
  flushSync(() => ep2Btn.click());
  await settle();
  expect(calls.some((c) => c.includes('/api/releases/tv') && c.includes('anime=true') && c.includes('Sousou'))).toBe(true);
  expect(rendered.container.querySelector('[data-testid="release-drawer"]')).toBeTruthy();

  // Monitor button resolves TVMaze ID and calls /api/series/monitor
  const monitorBtn = rendered.container.querySelector('[data-testid="anime-monitor-toggle"]') as HTMLElement;
  flushSync(() => monitorBtn.click());
  await settle();
  expect(calls).toContain('/api/series/monitor');
  expect(monitorBtn.textContent?.trim()).toBe('Monitoring');

  globalThis.fetch = realFetch;
});

test('anime film hides episode list and queues movie releases', async () => {
  const calls: string[] = [];
  globalThis.fetch = (path: string) => {
    calls.push(path);
    if (path === '/api/anime/21519/details') {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(moviePayload) };
    }
    if (path.startsWith('/api/releases/movie')) {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify([]) };
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/anime/21519', '');
  const rendered = render(AnimeDetailPage);
  await settle();

  expect(rendered.container.querySelector('[data-testid="anime-episodes"]')).toBeNull();
  const chooseBtn = rendered.container.querySelector('[data-testid="anime-choose-release"]') as HTMLElement;
  expect(chooseBtn.textContent?.trim()).toBe('Choose Release');
  expect(rendered.container.querySelector('[data-testid="download-all-btn"]')).toBeNull();
  flushSync(() => chooseBtn.click());
  await settle();
  expect(calls.some((c) => c.startsWith('/api/releases/movie'))).toBe(true);

  globalThis.fetch = realFetch;
});

test('anime series Download All opens profile modal and submits anime bulk download', async () => {
  const bodies: Record<string, string[]> = {};
  globalThis.fetch = (path: string, options?: Record<string, unknown>) => {
    if (typeof options?.body === 'string') {
      bodies[path] = [...(bodies[path] ?? []), options.body];
    }
    if (path === '/api/anime/154587/details') {
      return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(seriesPayload) };
    }
    if (path === '/api/queue/download/all') {
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () =>
          JSON.stringify({ status: 'ok', queued: [{ infohash: 'a1' }], queued_count: 1, skipped_existing: 1, not_found: [] }),
      };
    }
    throw new Error(`unmocked ${path}`);
  };

  setLocation('/anime/154587', '');
  const rendered = render(AnimeDetailPage);
  await settle();

  const btn = rendered.container.querySelector('[data-testid="download-all-btn"]') as HTMLButtonElement;
  expect(btn).toBeTruthy();
  flushSync(() => btn.click());
  expect(rendered.container.querySelector('[data-testid="download-profile-modal"]')).toBeTruthy();

  flushSync(() => {
    (rendered.container.querySelector('[data-testid="profile-res-720p"]') as HTMLButtonElement).click();
    (rendered.container.querySelector('[data-testid="profile-confirm-btn"]') as HTMLButtonElement).click();
  });
  await settle();

  expect(bodies['/api/queue/download/all']?.length).toBe(1);
  const payload = JSON.parse(bodies['/api/queue/download/all'][0]);
  expect(payload.anime).toBe(true);
  expect(payload.alt_title).toBe('Sousou no Frieren');
  expect(payload.resolution).toBe('720p');
  expect(payload.seasons).toEqual([{ season_number: 1, episodes: [1, 2] }]);

  globalThis.fetch = realFetch;
});
