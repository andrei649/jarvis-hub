/* The chat turn of the short browser check (playwright.smoke.config.ts). Nothing is stubbed: the
   page sends the question to the real hub, the hub asks the lane's loopback model, and the reply
   comes back over the real stream. The ordinary HUD lane has no model and ignores this file. */
import { test, expect } from '@playwright/test';

test('a chat turn is answered by the hub and is still there after a reload', { tag: '@smoke:chat' }, async ({ page }, testInfo) => {
  // a repeated run (E2E_SOAK_ITERATIONS) finds the earlier turns on the same hub: each asks its own question
  const question = `Which colour is smoke lamp ${testInfo.repeatEachIndex + 1}?`;
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto('/v2', { waitUntil: 'domcontentloaded' });
  await page.locator('[data-composer]').first().fill(question);
  await page.locator('[data-composer-send]').first().click();

  const asked = page.locator('[data-turn="owner"]').filter({ hasText: question });
  // the turn right after the question, with the loopback model's fixed answer (tests/support/fake_openai_server.py)
  const reply = asked.locator('xpath=following-sibling::*[1][@data-turn="reply"]').locator('[data-turn-body]')
    .filter({ hasText: 'I could not find this in the company documents.' });
  await expect(asked).toBeVisible();
  await expect(reply).toBeVisible({ timeout: 30_000 });

  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(asked).toBeVisible();
  await expect(reply).toBeVisible();
});
