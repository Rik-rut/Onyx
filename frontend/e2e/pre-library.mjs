// Task 6.4 (b): library music rows render the watch's playlist cover instead
// of the track's album cover.  Runs after a completed track row has been
// seeded into the database for the watch created by pre-bugs.mjs.
import { openApp, BASE, OUT } from './lib.mjs';

const { browser, page } = await openApp();
try {
  await page.goto(`${BASE}/library?kind=music`);
  await page.locator('[data-testid="library-page"]').waitFor({ timeout: 30_000 });
  await page
    .locator('[data-testid="library-row"][data-kind="music"]')
    .first()
    .waitFor({ timeout: 30_000 });
  // Let the cover images land before the shot.
  await page.waitForTimeout(3_000);
  await page.screenshot({ path: `${OUT}/pre-b-playlist-cover-in-library.png` });
} finally {
  await browser.close();
}
