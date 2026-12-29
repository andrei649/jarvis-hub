/* H189: Ctrl K finds a session, a project and a skill in one list and opens each. Nothing is stubbed:
   the real hub with a new home (playwright.deep-links.config.ts), a real conversation and a real board. */
import { expect, test, type Page } from '@playwright/test';

const composer = (page: Page) => page.locator('[data-composer]');
const field = (page: Page) => page.getByRole('combobox', { name: /^Search pages/ });
const rows = (page: Page) => page.locator('[data-cmd="list"] [data-command]');
const address = (page: Page) => { const url = new URL(page.url()); return url.pathname + url.search + url.hash; };

async function search(page: Page, words: string) {
  await page.keyboard.press('Control+k');
  await field(page).fill(words);
  await expect(page.locator('[data-cmd="notes"]')).toHaveCount(0);   // every source answered
}

test('finds a session, a project and a skill in one ranked list and opens each with Enter', async ({ page }) => {
  test.setTimeout(120_000);
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
  await page.goto('/v2/chat');
  await composer(page).fill('Quokka feeding times at the reserve');
  await page.locator('[data-composer-send]').click();
  await expect(page.locator('[data-turn="reply"] [data-turn-body]').filter({ hasText: 'The smoke lamp is green.' })).toBeVisible({ timeout: 30_000 });
  await expect(page).toHaveURL(/\?session=[\w-]+&instance=[\w-]+$/);
  const chat = address(page), id = new URL(page.url()).searchParams.get('session')!;
  const { board, skill } = await page.evaluate(async () => {
    const csrf = (await (await fetch('/api/auth/session')).json()).csrf_token;
    const made = await fetch('/api/workshop/boards', { method: 'POST', body: JSON.stringify({ title: 'Reserve for the quokka' }),
      headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-CSRF-Token': csrf } : {}) } });
    return { board: (await made.json()).board.id as string, skill: Object.keys((await (await fetch('/skills')).json()).skills)[0] };
  });
  await composer(page).fill('/new');
  await page.locator('[data-composer-send]').click();
  await expect(page.locator('[data-turn="owner"]').filter({ hasText: 'Quokka' })).toHaveCount(0);

  await page.goto('/v2/work');
  await search(page, 'quokka');
  await expect(rows(page).nth(0)).toHaveAttribute('data-command', `session:${id}`);   // starts the title
  await expect(rows(page).nth(1)).toHaveAttribute('data-command', `project:${board}`);   // a word of the title
  await page.keyboard.press('Enter');
  await expect(page.locator('[data-turn="owner"]').filter({ hasText: 'Quokka feeding times' })).toBeVisible();
  expect(address(page)).toBe(chat);

  await search(page, 'reserve quokka');
  await expect(rows(page)).toHaveCount(2);
  await page.locator(`[data-command="project:${board}"]`).click();
  await expect(page.locator('#n-ws-board-select')).toHaveValue(board);

  await search(page, skill);
  await expect(page.locator(`[data-command="skill:${skill}"]`)).toBeVisible();
  await page.locator(`[data-command="skill:${skill}"]`).click();
  await expect(page.getByRole('button', { name: `close ${skill}`, exact: true })).toBeVisible();

  await search(page, id);
  await expect(rows(page).nth(0)).toHaveAttribute('data-command', `session:${id}`);
  await page.keyboard.press('Enter');
  await expect(page.locator('[data-turn="owner"]').filter({ hasText: 'Quokka feeding times' })).toBeVisible();
});
