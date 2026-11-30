// Shared helpers for the fix-music-section-bugs E2E scripts.
//
// The app is expected to run at http://127.0.0.1:3698.  Login tries the
// credentials a previous run set through the gate (admin / onyx-e2e-2026) and
// falls back to a freshly seeded default account (admin / 1234, gate on).
// Screenshots land in the OpenSpec change folder so the planning artifacts
// and their evidence sit together.
import { chromium } from 'playwright';

export const BASE = 'http://127.0.0.1:3698';
export const OUT = 'E:/Web Development/Onyx/openspec/changes/fix-music-section-bugs/e2e';

export async function openApp() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.goto(BASE);
  const login = page.locator('[data-testid="login-form"]');
  if (await login.count()) {
    const attempts = [
      ['admin', 'onyx-e2e-2026'],
      ['admin', '1234'],
    ];
    let entered = false;
    let gated = false;
    for (const [username, password] of attempts) {
      await page.locator('[data-testid="login-username"]').fill(username);
      await page.locator('[data-testid="login-password"]').fill(password);
      await page.locator('[data-testid="login-submit"]').click();
      entered = await page
        .locator('[data-testid="sidebar"]')
        .waitFor({ timeout: 5_000 })
        .then(() => true, () => false);
      if (entered) break;
      // A login on the default credentials lands on the credentials gate
      // rather than the sidebar: that is still in, and the gate is handled
      // below.
      gated = (await page.locator('[data-testid="credentials-gate"]').count()) > 0;
      if (gated) break;
    }
    if (!entered && !gated) throw new Error('login failed for both credential pairs');
    if (gated) {
      await page.locator('[data-testid="gate-username"]').fill('admin');
      await page.locator('[data-testid="gate-password"]').fill('onyx-e2e-2026');
      await page.locator('[data-testid="gate-submit"]').click();
      await page.locator('[data-testid="sidebar"]').waitFor({ timeout: 10_000 });
    }
  }
  return { browser, page };
}
