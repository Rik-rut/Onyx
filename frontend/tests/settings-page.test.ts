import { expect, test } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { flushSync } from 'svelte';
import SettingsPage from '../src/components/SettingsPage.svelte';
import type { ConfigValues } from '../src/lib/api';
import { answerConfirmation, confirmation } from '../src/lib/stores/ui.svelte';

declare const globalThis: {
  fetch: (
    path: string,
    options?: { method?: string; headers?: Record<string, string>; body?: string },
  ) => {
    ok: boolean;
    status: number;
    statusText: string;
    text: () => Promise<string>;
  };
};

const realFetch = globalThis.fetch;

const settle = async () => {
  for (let round = 0; round < 40; round += 1) await null;
};

const INITIAL_CONFIG: ConfigValues = {
  download_root: '/downloads',
  library_root: '/downloads',
  import_mode: 'hardlink',
  prefer_season_packs: true,
  max_concurrent_downloads: 3,
  max_download_speed_kbps: 0,
  max_upload_speed_kbps: 0,
  resolutions: ['1080p', '720p'],
  seeding_policy: 'ratio',
  subtitles_enabled: true,
  subtitles_forced_only: false,
  subtitle_languages: ['en', 'es'],
  // Server defaults for the Music section (src/arr/config/settings.py).
  music_format: 'best',
  music_trash_days: 14,
  music_write_m3u: true,
  cookies_file: '',
};

const SECTION_LABELS = ['Storage & Import', 'Transfers & Quality', 'Seeding', 'Subtitles', 'Music'];
const SECTION_FIELDS: Record<string, string[]> = {
  storage: ['download_root', 'library_root', 'import_mode', 'prefer_season_packs'],
  transfers: ['max_concurrent_downloads', 'max_download_speed_kbps', 'max_upload_speed_kbps', 'resolutions'],
  seeding: ['seeding_policy'],
  subtitles: ['subtitles_enabled', 'subtitles_forced_only', 'subtitle_languages'],
  music: ['music_format', 'music_trash_days', 'music_write_m3u', 'cookies_file'],
};

interface Call {
  method: string;
  path: string;
  body?: Record<string, unknown>;
}

let calls: Call[] = [];

function ok(body: unknown) {
  return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(body) };
}

function fail(status: number, detail: string) {
  return {
    ok: false,
    status,
    statusText: status === 409 ? 'Conflict' : 'Internal Server Error',
    text: async () => JSON.stringify({ detail }),
  };
}

function serveOk(): void {
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    const method = options?.method ?? 'GET';
    const body = options?.body ? (JSON.parse(options.body) as Record<string, unknown>) : undefined;
    calls.push({ method, path, body });
    if (method === 'PUT') return ok({ status: 'saved', config: { ...INITIAL_CONFIG, ...body } });
    return ok(INITIAL_CONFIG);
  };
}

function element(container: HTMLElement, testId: string): HTMLElement {
  return container.querySelector(`[data-testid="${testId}"]`) as HTMLElement;
}

function click(node: HTMLElement | null): void {
  if (!node) throw new Error('missing element to click');
  flushSync(() => node.click());
}

function fields(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll('[data-testid="setting-row"]')).map(
    (row) => row.getAttribute('data-field') ?? '',
  );
}

function puts(): Call[] {
  return calls.filter((call) => call.method === 'PUT');
}

test('sections edit real /api/config fields, track dirty state across tabs, discard resets, and save posts one PUT', async () => {
  calls = [];
  serveOk();
  const rendered = render(SettingsPage);
  await settle();
  const container = rendered.container;

  const navButtons = Array.from(container.querySelectorAll('[data-testid="settings-section-nav"] button'));
  expect(navButtons.map((button) => button.textContent?.trim())).toEqual(SECTION_LABELS);
  expect(navButtons.map((button) => button.getAttribute('data-active'))).toEqual([
    'true',
    'false',
    'false',
    'false',
    'false',
  ]);
  expect(fields(container)).toEqual(SECTION_FIELDS.storage);
  expect(puts()).toEqual([]);

  for (const key of ['transfers', 'seeding', 'subtitles', 'music']) {
    click(element(container, `settings-nav-${key}`));
    expect(element(container, `settings-nav-${key}`).getAttribute('data-active')).toBe('true');
    expect(element(container, 'settings-section').getAttribute('data-section')).toBe(key);
    expect(fields(container)).toEqual(SECTION_FIELDS[key]);
  }
  click(element(container, 'settings-nav-storage'));

  // Toggle prefer_season_packs and edit resolutions across tabs without saving yet.
  click(element(container, 'toggle-prefer_season_packs'));
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('true');
  expect(element(container, 'settings-dirty-state').textContent?.trim()).toBe('1 unsaved change');
  expect(element(container, 'discard-settings').hasAttribute('disabled')).toBe(false);
  expect(puts()).toEqual([]);

  click(element(container, 'settings-nav-transfers'));
  click(element(container, 'res-2160p'));
  expect(element(container, 'settings-dirty-state').textContent?.trim()).toBe('2 unsaved changes');
  expect(puts()).toEqual([]);

  // Discard reverts edits across all sections.
  click(element(container, 'discard-settings'));
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('false');
  expect(element(container, 'settings-dirty-state').textContent?.trim()).toBe('All changes saved');
  expect(element(container, 'res-2160p').getAttribute('aria-pressed')).toBe('false');
  expect(puts()).toEqual([]);

  // Edit prefer_season_packs + subtitle_languages, then Save in one PUT.
  click(element(container, 'settings-nav-storage'));
  click(element(container, 'toggle-prefer_season_packs'));
  click(element(container, 'settings-nav-subtitles'));
  const langInput = element(container, 'input-subtitle_languages') as HTMLInputElement;
  await fireEvent.input(langInput, { target: { value: 'en, ja, fr' } });
  flushSync();
  click(element(container, 'save-settings'));
  await settle();

  expect(puts()).toHaveLength(1);
  expect(puts()[0].path).toBe('/api/config');
  expect(puts()[0].body).toEqual({
    prefer_season_packs: false,
    subtitle_languages: ['en', 'ja', 'fr'],
  });
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('false');
  globalThis.fetch = realFetch;
});

test('a 500 on /api/config shows the detail and posts nothing', async () => {
  calls = [];
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    calls.push({ method: options?.method ?? 'GET', path });
    return fail(500, 'Settings unavailable: config backend offline');
  };

  const rendered = render(SettingsPage);
  await settle();

  expect(element(rendered.container, 'settings-error-message').textContent?.trim()).toBe(
    'Settings unavailable: config backend offline',
  );
  expect(element(rendered.container, 'settings-save-note').textContent).toContain('No changes posted');
  expect(rendered.container.querySelectorAll('[data-testid="setting-row"]')).toHaveLength(0);
  expect(rendered.container.querySelector('[data-testid="settings-section-nav"]')).toBeNull();
  expect(puts()).toEqual([]);
  globalThis.fetch = realFetch;
});

test('a 409 on /api/config degrades the same way', async () => {
  calls = [];
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    calls.push({ method: options?.method ?? 'GET', path });
    return fail(409, 'Settings locked: confirm the pending change first');
  };

  const rendered = render(SettingsPage);
  await settle();

  expect(element(rendered.container, 'settings-error-message').textContent?.trim()).toBe(
    'Settings locked: confirm the pending change first',
  );
  expect(rendered.container.querySelectorAll('[data-testid="setting-row"]')).toHaveLength(0);
  expect(puts()).toEqual([]);
  globalThis.fetch = realFetch;
});

test('the Music section edits audio settings and persists them through the save flow', async () => {
  calls = [];
  let rejectTrashDays = false;
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    const method = options?.method ?? 'GET';
    const body = options?.body ? (JSON.parse(options.body) as Record<string, unknown>) : undefined;
    calls.push({ method, path, body });
    if (method === 'PUT') {
      if (rejectTrashDays && body && Number(body.music_trash_days) < 0) {
        return fail(400, 'Invalid music_trash_days: must be >= 0');
      }
      return ok({ status: 'saved', config: { ...INITIAL_CONFIG, ...body } });
    }
    return ok(INITIAL_CONFIG);
  };
  const rendered = render(SettingsPage);
  await settle();
  const container = rendered.container;

  click(element(container, 'settings-nav-music'));
  expect(fields(container)).toEqual(SECTION_FIELDS.music);

  // The defaults come from the server config: best quality, 14-day trash,
  // playlist files on, no cookies file. Lossless is never offered.
  const format = element(container, 'select-music_format') as HTMLSelectElement;
  expect(Array.from(format.options).map((option) => option.value)).toEqual(['best', '320']);
  expect(format.value).toBe('best');
  const days = element(container, 'input-music_trash_days') as HTMLInputElement;
  expect(days.value).toBe('14');
  expect(element(container, 'toggle-music_write_m3u').getAttribute('aria-checked')).toBe('true');
  expect((element(container, 'input-cookies_file') as HTMLInputElement).value).toBe('');
  expect(puts()).toEqual([]);

  // A negative retention is rejected by the server; the 400 surfaces inline
  // and the change stays dirty so it can be corrected.
  await fireEvent.input(days, { target: { value: '-1' } });
  flushSync();
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('true');
  rejectTrashDays = true;
  click(element(container, 'save-settings'));
  await settle();
  expect(puts()).toHaveLength(1);
  expect(puts()[0].body).toEqual({ music_trash_days: -1 });
  expect(element(container, 'settings-save-error').textContent?.trim()).toBe(
    'Invalid music_trash_days: must be >= 0',
  );
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('true');

  // Correcting the value saves cleanly and rebases the dirty state.
  rejectTrashDays = false;
  await fireEvent.input(days, { target: { value: '7' } });
  flushSync();
  click(element(container, 'save-settings'));
  await settle();
  expect(puts()).toHaveLength(2);
  expect(puts()[1].body).toEqual({ music_trash_days: 7 });
  expect(element(container, 'settings-save-error')).toBeNull();
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('false');

  // Format, playlist files and the cookies path ride the same save flow.
  await fireEvent.change(format, { target: { value: '320' } });
  flushSync();
  click(element(container, 'toggle-music_write_m3u'));
  await fireEvent.input(element(container, 'input-cookies_file'), {
    target: { value: 'C:\\cookies.txt' },
  });
  flushSync();
  click(element(container, 'save-settings'));
  await settle();
  expect(puts()).toHaveLength(3);
  expect(puts()[2].body).toEqual({
    music_format: '320',
    music_write_m3u: false,
    cookies_file: 'C:\\cookies.txt',
  });
  expect(element(container, 'settings-actions').getAttribute('data-dirty')).toBe('false');
  globalThis.fetch = realFetch;
});

test('the repair action is confirmation-gated and reports per-track results', async () => {
  calls = [];
  let repairFails = false;
  globalThis.fetch = (path: string, options?: { method?: string; body?: string }) => {
    const method = options?.method ?? 'GET';
    const body = options?.body ? (JSON.parse(options.body) as Record<string, unknown>) : undefined;
    calls.push({ method, path, body });
    if (path === '/api/music/repair') {
      if (repairFails) return fail(500, 'repair backend offline');
      return ok({
        repaired: 1,
        skipped: 1,
        failed: 1,
        results: [
          { title: 'Aurora - Woken', status: 'repaired', reason: '' },
          { title: 'Aurora - Runaway', status: 'skipped', reason: 'referenced by a paused watch' },
          { title: 'Aurora - Missing', status: 'failed', reason: 'no metadata match' },
        ],
      });
    }
    if (method === 'PUT') return ok({ status: 'saved', config: { ...INITIAL_CONFIG, ...body } });
    return ok(INITIAL_CONFIG);
  };
  const rendered = render(SettingsPage);
  await settle();
  const container = rendered.container;

  click(element(container, 'settings-nav-music'));

  // Cancelling the confirmation posts nothing.
  click(element(container, 'settings-repair'));
  await settle();
  expect(confirmation()?.id).toBe('music-repair');
  expect(confirmation()?.kind).toBe('danger');
  expect(confirmation()?.message).toContain('Re-read source metadata');
  answerConfirmation(false);
  await settle();
  expect(calls.some((call) => call.path === '/api/music/repair')).toBe(false);
  expect(element(container, 'music-repair-report')).toBeNull();

  // Confirming posts {confirm: true} and the summary renders inline.
  click(element(container, 'settings-repair'));
  await settle();
  answerConfirmation(true);
  await settle();
  const post = calls.find((call) => call.path === '/api/music/repair');
  expect(post?.method).toBe('POST');
  expect(post?.body).toEqual({ confirm: true });
  expect(element(container, 'repair-count-repaired').textContent?.trim()).toBe('1 repaired');
  expect(element(container, 'repair-count-skipped').textContent?.trim()).toBe('1 skipped');
  expect(element(container, 'repair-count-failed').textContent?.trim()).toBe('1 failed');
  const rows = Array.from(container.querySelectorAll('[data-testid="music-repair-result"]'));
  expect(rows.map((row) => row.getAttribute('data-status'))).toEqual(['repaired', 'skipped', 'failed']);
  expect(rows[0].textContent).toContain('Aurora - Woken');
  expect(rows[1].textContent).toContain('referenced by a paused watch');
  expect(rows[2].textContent).toContain('no metadata match');
  expect(element(container, 'settings-repair-error')).toBeNull();

  // A failing repair shows the inline error instead of crashing the page.
  repairFails = true;
  click(element(container, 'settings-repair'));
  await settle();
  answerConfirmation(true);
  await settle();
  expect(element(container, 'settings-repair-error').textContent).toContain('repair backend offline');
  globalThis.fetch = realFetch;
});
