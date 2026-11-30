// Task 6.1: after .cache/arr (including arr.db) and the staging folder are
// deleted, the app starts with the default zero-config account — no watches,
// no downloads, no staging files — and the music section is empty.
import { openApp, BASE, OUT } from './lib.mjs';

const { browser, page } = await openApp();
try {
  await page.goto(`${BASE}/library?kind=music`);
  await page.locator('[data-testid="library-page"]').waitFor({ timeout: 30_000 });
  const tabs = page.locator('[data-testid="library-tabs"]');
  await tabs.waitFor({ timeout: 15_000 });
  // The Music filter is applied by the kind param even though no nav entry
  // carries it any more.
  console.log('empty: active filter =', await tabs.getAttribute('data-active'));
  await page.waitForTimeout(2_000);
  console.log('empty: music rows =', await page.locator('[data-testid="library-row"][data-kind="music"]').count());
  await page.screenshot({ path: `${OUT}/post-empty-library-music.png` });
  // With nothing downloaded, the My Media Music entry leaves the rail.
  console.log(
    'empty: My Media Music entry present =',
    (await page.locator('[data-testid="nav-library-kind-music"]').count()) > 0,
  );
  await page.screenshot({ path: `${OUT}/post-empty-sidebar.png` });
} finally {
  await browser.close();
}
