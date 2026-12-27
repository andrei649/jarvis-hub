/* H190 — the Command Center on a real hub: the four sections on one page, a support bundle saved
   from it, and a curator request that ends as a card in Decisions, not as something done. */
import { test, expect } from '@playwright/test';

test('one page serves sessions, system, usage and maintenance', async ({ page }) => {
  await page.addInitScript(() => { try { localStorage.setItem('hud.firstrun.dismissed', '1'); } catch { /* ignore */ } });
  const failures: string[] = [];
  page.on('pageerror', (e) => failures.push(e.message));
  await page.goto('/v2/console/command-center');
  const section = page.locator('[data-section]');
  await expect(section).toHaveAttribute('data-section', 'system');
  await expect(section.getByText('COMMAND CENTER', { exact: true })).toBeVisible();

  const sessions = page.waitForResponse((r) => r.url().includes('/sessions/page'));
  await page.getByRole('tab', { name: 'Sessions' }).click();
  expect((await sessions).status()).toBe(200);
  const usage = page.waitForResponse((r) => r.url().includes('/api/admin/apm'));
  await page.getByRole('tab', { name: 'Usage' }).click();
  expect((await usage).status()).toBe(200);

  await page.getByRole('tab', { name: 'Maintenance' }).click();
  await expect(page).toHaveURL(/#section=maintenance$/);
  await page.reload();
  await expect(section).toHaveAttribute('data-section', 'maintenance');
  await expect(page.locator('[data-operation="memory_reset"]')).toContainText('cannot be undone');

  await page.getByRole('button', { name: 'Open: Support bundle' }).click();
  const saved = page.waitForEvent('download');
  await page.getByRole('button', { name: /^download/i }).click();
  expect((await saved).suggestedFilename()).toMatch(/^nerva-support-bundle-.*\.json$/);

  await page.getByRole('button', { name: 'Rebuild now' }).click();
  await expect(page.getByText(/^rebuilt · \d+ files/)).toBeVisible({ timeout: 60_000 });

  await page.getByRole('button', { name: 'Open: Retire, restore or pin skills' }).click();
  await page.getByRole('button', { name: 'pause the nightly pass' }).click();
  const asked = page.waitForResponse((r) => r.url().endsWith('/api/curator/request'));
  await page.getByRole('button', { name: 'Ask for approval' }).click();
  const answer = await asked;
  expect(answer.status()).toBe(202);
  const card = String((await answer.json()).card_id);
  await expect(page.getByText(`card ${card} also waits in the Decision Inbox`)).toBeVisible();
  const pending = await page.request.get('/api/actions/pending');
  expect(JSON.stringify(await pending.json())).toContain(card);
  await page.getByRole('button', { name: 'Reject' }).click();
  await expect(page.getByText(/rejected, nothing changed/)).toBeVisible();
  expect(failures).toEqual([]);
});
