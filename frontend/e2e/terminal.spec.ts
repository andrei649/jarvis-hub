/* H138, H185 — a terminal in the app, with the real hub, real programs and a real browser. */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

const PYTHON = process.platform === 'win32' ? 'python' : 'python3';
const output = (page: Page) => page.getByRole('log', { name: /^What .* shows$/ });
const ticks = async (page: Page) => [...((await output(page).innerText()).matchAll(/^tick (\d+)$/gm))].map((found) => Number(found[1]));

test('a terminal streams, learns its size, and goes on while hidden and after a reload', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto('/v2');
  await page.locator('body').click();
  await page.keyboard.press('Control+`');                                   // from any page
  await expect(page).toHaveURL(/\/v2\/console\/terminal/);
  await page.getByRole('button', { name: 'New terminal' }).click();

  await page.getByRole('textbox', { name: 'Command' }).fill('ls | sort');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('alert')).toContainText('this terminal starts none');   // said once, beside the line

  await page.getByRole('textbox', { name: 'Command' }).fill(`${PYTHON} ticker.py`);
  await page.getByLabel('Let me type into it while it runs').check();
  await page.getByRole('button', { name: 'Ask to run' }).click();
  const card = page.getByRole('group', { name: 'Run this program?' });
  await expect(card).toContainText('is not asked about again');
  await expect(output(page)).not.toContainText('started');
  await card.getByRole('button', { name: 'Run it', exact: true }).click();

  await expect(output(page)).toContainText('started');
  await expect(output(page)).toContainText('tick 3');                       // and it still runs
  const pid = (await output(page).innerText()).match(/started (\d+)/)![1];
  const size = (await output(page).innerText()).match(/size (\d+)x(\d+)/)!;
  await page.setViewportSize({ width: 820, height: 640 });
  await expect.poll(async () => [...(await output(page).innerText()).matchAll(/size (\d+)x\d+/g)].length).toBeGreaterThan(1);
  const now = [...(await output(page).innerText()).matchAll(/size (\d+)x\d+/g)].pop()!;
  expect(Number(now[1])).not.toBe(Number(size[1]));

  await page.getByLabel('Type into the program').fill('good morning');
  await page.keyboard.press('Enter');
  await expect(output(page)).toContainText('heard good morning');
  await page.screenshot({ path: test.info().outputPath('running.png') });
  const axe = await new AxeBuilder({ page }).include('#terminal-shown').analyze();
  expect(axe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')).toEqual([]);

  await page.keyboard.press('Control+`');                                   // back to where the key was pressed
  await expect(page).toHaveURL(/\/v2\/cockpit$/);
  await page.waitForTimeout(700);
  await page.keyboard.press('Control+`');
  await expect(output(page)).toContainText(`started ${pid}`);
  await page.reload();
  await expect(output(page)).toContainText(`started ${pid}`);
  await expect.poll(() => ticks(page).then((all) => all.length)).toBeGreaterThan(5);
  const all = await ticks(page);
  expect(all).toEqual(all.map((_, i) => i + 1));                            // each line once, none missing

  await page.getByRole('button', { name: 'Ctrl+C' }).click();
  await expect(output(page)).toContainText('KeyboardInterrupt');
  await expect(page.getByRole('textbox', { name: 'Command' })).toBeVisible();
  await page.getByRole('button', { name: 'New terminal' }).click();
  await expect(page.getByRole('tab')).toHaveCount(2);
  await page.keyboard.press('Control+Shift+ArrowUp');
  await expect(output(page)).toContainText(`started ${pid}`);
  for (const left of [1, 0]) {
    await page.getByRole('button', { name: /^Close / }).click();
    await expect(page.getByRole('tab')).toHaveCount(left);
  }
});
