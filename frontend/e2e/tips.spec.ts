/* H663 — a tip in a real browser: beside its place, readable by axe, without the focus, gone for good
   once closed; and the switch that also refuses the tips of the agents. When it stays away (a reply, a
   draft, a dialog) is src/test/tips.test.tsx. */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

test.use({ storageState: { cookies: [], origins: [] } });
const APPEARANCE = '/api/preferences/appearance';
const tip = (page: Page) => page.getByRole('region', { name: 'Tip from Nerva' });

async function open(page: Page, path = '/v2/chat') {
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
  await page.clock.install();
  await page.goto(path);
  await expect(page.locator('[data-composer]')).toBeVisible();
}
const quiet = (page: Page) => page.clock.runFor(22_000);

for (const scheme of ['dark', 'light'] as const) {
  test(`a tip stands beside its place, has no accessibility fault and does not come back · ${scheme}`, async ({ page, request }) => {
    await request.put(APPEARANCE, { data: { look: 'ledger', scheme, lang: 'en', tips: 'on' } });
    await open(page);
    await page.locator('[data-composer]').focus();
    await quiet(page);
    await expect(tip(page)).toContainText('finds any page');
    await expect(page.locator('[data-composer]')).toBeFocused();
    const [bubble, place] = [await tip(page).boundingBox(), await page.locator('[data-anchor="console"]').boundingBox()];
    expect(Math.abs(bubble!.y - (place!.y + place!.height))).toBeLessThan(40);
    expect(bubble!.x).toBeGreaterThanOrEqual(0);
    expect(bubble!.x + bubble!.width).toBeLessThanOrEqual(page.viewportSize()!.width);
    const found = await new AxeBuilder({ page }).include('[data-pointer]').withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
    expect(found.violations.map((one) => `${one.id}: ${one.nodes[0].failureSummary}`)).toEqual([]);

    // from the keyboard: closed from the message box or from inside the bubble, and back to where the owner was
    if (scheme === 'dark') await tip(page).getByRole('button', { name: 'Close' }).focus();
    await page.keyboard.press('Escape');
    await expect(tip(page)).toHaveCount(0);
    await expect(page.locator('[data-composer]')).toBeFocused();
    await page.reload();
    await expect(page.locator('[data-composer]')).toBeVisible();
    await quiet(page);
    await expect(tip(page)).toHaveCount(0);
  });
}

test('tips are turned off on Personalisation, for the agents too, and on again', async ({ page, request }) => {
  const post = () => request.post('/api/canvas/post', { data: { agent: 'jarvis', type: 'tip', payload: { target: 'console', caption: 'Find it here' } } });
  await request.put(APPEARANCE, { data: { look: 'ledger', scheme: 'dark', lang: 'en', tips: 'on' } });
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
  await page.goto('/v2/console/appearance');
  const tips = page.getByRole('radiogroup', { name: 'Tips' });
  // a choice made before the page has read the hub is answered 409 once, and sent again
  const saved = () => page.waitForResponse((r) => r.url().endsWith(APPEARANCE) && r.request().method() === 'PUT' && r.ok());
  let done = saved();
  await tips.getByRole('radio', { name: 'Off' }).click();
  await done;
  const refused = await post();
  expect([refused.status(), (await refused.json()).reason]).toEqual([409, 'tips_off']);

  done = saved();
  await tips.getByRole('radio', { name: 'On' }).click();
  await done;
  expect((await post()).status()).toBe(200);
  await expect(page.getByRole('dialog', { name: 'Tip' })).toContainText('Find it here');
  done = saved();
  await page.getByRole('dialog', { name: 'Tip' }).getByRole('button', { name: 'Stop showing tips' }).click();
  await done;
  await expect(page.locator('[data-pointer]')).toHaveCount(0);
  await expect(tips.getByRole('radio', { name: 'Off' })).toBeChecked();
  await request.put(APPEARANCE, { data: { tips: 'on' } });
});
