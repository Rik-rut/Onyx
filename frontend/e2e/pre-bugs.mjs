// Task 6.4: capture the three documented music bugs as they stand in the
// current code, before any fix is applied.
//
//   node pre-bugs.mjs a   — the duplicate `Music` entry in the My Media sidebar
//   node pre-bugs.mjs c   — the single-track download failure ("yt-dlp reported
//                           success but left no file"), driven home by the stale
//                           NA.webm sitting in the staging folder
//   node pre-bugs.mjs d   — a playlist watch whose sweep records the same
//                           failure for its tracks
//
// (b) — the library rendering the playlist cover for a track — is
// pre-library.mjs, which runs after a completed track row has been seeded in
// the database for the watch created by the `d` step.
import { openApp, BASE, OUT } from './lib.mjs';

const mode = process.argv[2] || 'all';
const { browser, page } = await openApp();
try {
  if (mode === 'a' || mode === 'all') {
    // The My Media group carries a Music entry that is the Library view in
    // disguise, next to the Browse group's real /music destination.  The
    // entry only renders once the library has loaded (its badge counts
    // downloaded tracks), and the library is fetched by a view mount — so
    // navigate to /music first, then wait for the badge to be non-zero.
    await page.goto(`${BASE}/music`);
    await page.locator('[data-testid="music-page"]').waitFor({ timeout: 20_000 });
    for (let i = 0; i < 45; i += 1) {
      const badge = page.locator('[data-testid="nav-count-music"]');
      if ((await badge.count()) > 0 && (await badge.textContent())?.trim() !== '0') break;
      await page.waitForTimeout(1_000);
    }
    const entry = page
      .locator('[data-section="media"]')
      .locator('[data-testid="nav-library-kind-music"]');
    console.log('a: My Media Music entry present =', (await entry.count()) > 0);
    await page.screenshot({ path: `${OUT}/pre-a-duplicate-music-entry.png` });
  }

  if (mode === 'c' || mode === 'all') {
    // A single-track download from the music section's search results.
    // The stale NA.webm in .staging/music makes yt-dlp exit clean without
    // writing a file, so the fetch reads "success, no file".
    await page.goto(`${BASE}/music`);
    await page.locator('[data-testid="music-page"]').waitFor({ timeout: 20_000 });
    const input = page.locator('[data-testid="music-query-input"]');
    await input.fill('Dune');
    await input.press('Enter');
    const download = page.locator('[data-testid="search-track-download"]').first();
    await download.waitFor({ timeout: 60_000 });
    await download.click();
    const failure = page.locator('[data-testid="music-action-error"]');
    await failure.waitFor({ state: 'visible', timeout: 180_000 });
    console.log('c: failure message =', (await failure.textContent())?.trim());
    await page.screenshot({ path: `${OUT}/pre-c-download-failure.png` });
  }

  if (mode === 'd' || mode === 'all') {
    // The watch's sweep: its failed count grows as tracks give up on the
    // shared NA.* staging file.
    await page.goto(`${BASE}/playlists`);
    await page.locator('[data-testid="watch-card"]').first().waitFor({ timeout: 120_000 });
    for (let i = 0; i < 72; i += 1) {
      if ((await page.locator('[data-testid="watch-failed"]').count()) > 0) break;
      await page.reload();
      await page
        .locator('[data-testid="watch-card"]')
        .first()
        .waitFor({ timeout: 30_000 });
      await page.waitForTimeout(4_000);
    }
    console.log(
      'd: watch failed count visible =',
      (await page.locator('[data-testid="watch-failed"]').count()) > 0,
    );
    await page.screenshot({ path: `${OUT}/pre-d-watch-sweep-failures.png` });
  }
} finally {
  await browser.close();
}
