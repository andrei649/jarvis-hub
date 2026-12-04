import { expect, test } from '@playwright/test';

test('archived chat actions fit the session row at phone and desktop widths', async ({ page, baseURL }) => {
  const id = 'session_' + 'a'.repeat(32);
  const row = { id, title: 'Reading list', archived_at: '2026-12-04', pinned_at: '2026-12-04' };
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === new URL(baseURL!).origin && url.pathname.startsWith('/v2/')) return route.continue();
    if (url.pathname === '/sessions/page') {
      return route.fulfill({ json: { sessions: url.searchParams.get('archived') === 'true' ? [row] : [], next_cursor: null } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/v2/console/sessions');
  await page.getByRole('tab', { name: 'archived' }).click();
  const actions = page.locator('.n-row').filter({ has: page.getByLabel('unpin ' + id) });
  await expect(actions).toBeVisible();
  for (const width of [320, 390, 768, 1366]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await actions.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    for (const button of await actions.getByRole('button').all()) {
      await button.click({ trial: true });
      const box = await button.boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    }
  }
});
