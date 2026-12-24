/* The chat turn of the short browser check (playwright.smoke.config.ts). Nothing is stubbed: the
   page sends the question to the real hub, the hub asks the lane's loopback model, and the reply
   comes back over the real stream. The ordinary HUD lane has no model and ignores this file. */
import { test, expect } from '@playwright/test';

test('a chat turn is answered by the hub and is still there after a reload', { tag: '@smoke:chat' }, async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto('/v2', { waitUntil: 'domcontentloaded' });
  await page.locator('[data-composer]').first().fill('Which colour is the smoke lamp?');
  await page.locator('[data-composer-send]').first().click();

  // the loopback model's fixed answer (tests/support/fake_openai_server.py)
  const asked = page.locator('[data-turn="owner"] [data-turn-body]').filter({ hasText: 'Which colour is the smoke lamp?' });
  const reply = page.locator('[data-turn="reply"] [data-turn-body]').filter({ hasText: 'I could not find this in the company documents.' });
  await expect(asked).toBeVisible();
  await expect(reply).toBeVisible({ timeout: 30_000 });

  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(asked).toBeVisible();
  await expect(reply).toBeVisible();
});
