// Tasks 6.2 / 6.3: post-fix verification, run after the SPA is rebuilt.
//
//   node post-fix.mjs watch — add a watch for the NBA 2K27 soundtrack
//                             playlist through the music section, wait out
//                             the whole sweep, then screenshot the Library's
//                             Music filter so each song shows its album's
//                             cover, not the playlist cover.
//   node post-fix.mjs track — download the single track from its pasted
//                             link and verify the outcome: the track
//                             downloads, or its failure reason is shown.
import { openApp, BASE, OUT } from './lib.mjs';

const mode = process.argv[2] || 'watch';
const { browser, page } = await openApp();
try {
  if (mode === 'watch') {
    await page.goto(`${BASE}/music`);
    await page.locator('[data-testid="music-page"]').waitFor({ timeout: 30_000 });
    const input = page.locator('[data-testid="music-query-input"]');
    await input.fill('https://open.spotify.com/playlist/1SslbcItuTe4M2J7s24QPh');
    await input.press('Enter');
    await page.locator('[data-testid="opened-playlist"]').waitFor({ timeout: 60_000 });
    console.log(
      'watch: opened playlist =',
      (await page.locator('[data-testid="opened-playlist-name"]').textContent())?.trim(),
    );

    // The watch request blocks until the whole sweep finishes (98 tracks is
    // roughly ten minutes).  A navigation before it resolves would drop the
    // in-flight POST, so capture the request first and await its response.
    const watchRequest = page.waitForRequest(
      (req) => req.url().includes('/api/playlists') && req.method() === 'POST',
      { timeout: 2_500_000 },
    );
    await page.locator('[data-testid="playlist-watch-from-header"]').click();
    const request = await watchRequest;
    console.log('watch: sweep in flight, waiting for the response...');
    const response = await request.response();
    console.log('watch: sweep response status =', response?.status());
    const body = await response?.json().catch(() => null);
    const sweep = body?.sweep;
    if (sweep) {
      console.log(
        'watch: sweep =',
        `${sweep.downloaded.length} downloaded, ${sweep.failed.length} failed, complete=${sweep.complete}`,
      );
    }

    // The watch is in the playlists list: its counts prove the sweep ran.
    await page.goto(`${BASE}/playlists`);
    await page.locator('[data-testid="watch-card"]').first().waitFor({ timeout: 30_000 });
    console.log(
      'watch: card =',
      (await page.locator('[data-testid="watch-card"]').first().textContent())
        ?.replace(/\s+/g, ' ')
        .trim(),
    );
    await page.screenshot({ path: `${OUT}/post-watch-card.png` });

    // The Library's Music filter: rows carry the album covers the sweep
    // recorded, so the artwork varies row to row instead of being one
    // playlist cover repeated.
    await page.goto(`${BASE}/library?kind=music`);
    await page.locator('[data-testid="library-page"]').waitFor({ timeout: 30_000 });
    const rows = page.locator('[data-testid="library-row"][data-kind="music"]');
    await rows.first().waitFor({ timeout: 60_000 });
    const rowCount = await rows.count();
    const coverCount = await rows.locator('img').count();
    const srcs = await rows
      .locator('img')
      .evaluateAll((imgs) => Array.from(new Set(imgs.map((img) => img.src))));
    console.log('watch: music rows =', rowCount);
    console.log('watch: rows with cover img =', coverCount);
    console.log('watch: distinct cover urls =', srcs.length);
    for (const src of srcs.slice(0, 8)) console.log('  ', src);
    await page.screenshot({ path: `${OUT}/post-library-music-covers.png` });
  }

  if (mode === 'track') {
    await page.goto(`${BASE}/music`);
    await page.locator('[data-testid="music-page"]').waitFor({ timeout: 30_000 });
    const input = page.locator('[data-testid="music-query-input"]');
    await input.fill('https://open.spotify.com/track/5NgjXaVAsC3JIia1h9cxcG?si=9b3b89124b514787');
    await input.press('Enter');

    // The pasted track link either opens a row with a Download button, or the
    // reader refuses it and the search panel says why.  The task accepts
    // either outcome, so wait for whichever one lands.
    const download = page.locator('[data-testid="search-track-download"]').first();
    const searchError = page.locator('[data-testid="error-search"]');
    let opened = false;
    for (let i = 0; i < 60 && !opened; i += 1) {
      if ((await download.count()) > 0) {
        opened = true;
        break;
      }
      if ((await searchError.count()) > 0) break;
      await page.waitForTimeout(1_000);
    }

    if ((await searchError.count()) > 0) {
      // The reader's refusal is the failure reason: a bare track URL is a
      // player page, not a list, and the panel says so instead of crashing.
      console.log(
        'track: refusal =',
        (await page.locator('[data-testid="error-search-message"]').textContent())?.trim(),
      );
      await page.screenshot({ path: `${OUT}/post-single-track.png` });
    } else {
      console.log(
        'track: row =',
        (await page.locator('[data-testid="music-search-row"]').first().textContent())
          ?.replace(/\s+/g, ' ')
          .trim(),
      );
      await download.click();

      // Success lands as a toast; a failure lands in the inline action error.
      // The toast auto-dismisses after seven seconds, so poll for either and
      // read it as soon as it appears.
      const actionError = page.locator('[data-testid="music-action-error"]');
      let outcome = null;
      for (let i = 0; i < 240 && outcome === null; i += 1) {
        const toast = page.locator('[data-testid^="toast-"]');
        if ((await toast.count()) > 0) {
          outcome = 'toast';
          console.log('track: toast =', (await toast.first().textContent())?.trim());
          break;
        }
        if ((await actionError.count()) > 0) {
          outcome = 'error';
          console.log('track: failure message =', (await actionError.textContent())?.trim());
          break;
        }
        await page.waitForTimeout(1_000);
      }
      console.log('track: outcome =', outcome ?? 'timeout');
      await page.screenshot({ path: `${OUT}/post-single-track.png` });
    }
  }
} finally {
  await browser.close();
}
