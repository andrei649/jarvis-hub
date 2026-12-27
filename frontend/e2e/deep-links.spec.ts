/* H129 — open every supported surface from a bookmark after refresh. Nothing is stubbed: the real hub
   serves the pages, and the conversations are two real ones on it (playwright.deep-links.config.ts).
   The list of pages is the app's own registry, so a page added to it is opened here too. */
import { expect, test, type Browser, type Page } from '@playwright/test';
import { CONSOLE_PANELS } from '../src/console-routes';
import { HUD_MODES } from '../src/hud-modes';
import { pageForRoute, pageTitle } from '../src/nav/routes';

const ready = (page: Page) => page.addInitScript(() => {
  localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1');
});
const address = (page: Page) => { const url = new URL(page.url()); return url.pathname + url.search; };

const routes = [
  ...HUD_MODES.map(mode => ({ path: `/v2/${mode}`, mode, panel: null as string | null })),
  { path: '/v2/console', mode: 'console', panel: null as string | null },
  ...CONSOLE_PANELS.map(({ id }) => ({ path: `/v2/console/${id}`, mode: 'console', panel: id })),
];

for (const [name, query] of [['and again after a refresh', ''], ['in the demo sample', '?demo=1']] as const) {
  test(`every page opens from its own address ${name}`, async ({ page }) => {
    test.setTimeout(900_000);
    await ready(page);
    const problems: string[] = [];
    const writes: string[] = [];
    page.on('pageerror', error => problems.push(`${address(page)}: ${error.message}`));
    page.on('request', request => {
      const path = new URL(request.url()).pathname;
      if (request.method() !== 'GET' && !path.includes('analytics')) writes.push(`${address(page)}: ${request.method()} ${path}`);
    });
    for (const route of routes) {
      const { area, entry } = pageForRoute(route);
      const heading = (entry.landing && area ? area : entry).label.en;   // an area's first page carries its name
      for (const step of query ? ['bookmark'] as const : ['bookmark', 'refresh'] as const) {
        await test.step(`${step} ${route.path}`, async () => {
          if (step === 'bookmark') await page.goto(route.path + query, { waitUntil: 'commit' });
          else await page.reload({ waitUntil: 'commit' });
          await expect.soft(page).toHaveTitle(pageTitle(route));
          if (route.mode === 'glance') await expect.soft(page.locator('[data-glance]')).toBeVisible();
          else {
            await expect.soft(page.locator('[data-frame="masthead"]')).toBeVisible();
            if (!['cockpit', 'chat'].includes(route.mode)) {
              await expect.soft(page.locator('[data-frame="page"]').getByRole('heading', { level: 1, name: heading, exact: true })).toBeVisible();
            } else await expect.soft(page.locator('[data-composer]').first()).toBeVisible();
          }
          if (route.panel) await expect.soft(page.locator(`[data-frame="page"] [data-panel="${route.panel}"]`)).toBeVisible();
          await expect.soft(page.getByText('Page not found')).toHaveCount(0);
          // the Chat page also names the conversation it shows
          expect.soft(address(page).replace(/([?&])session=[^&]+&instance=[^&]+/, '')).toBe(route.path + query);
        });
      }
    }
    expect(problems).toEqual([]);
    expect(writes).toEqual([]);
  });
}

const asked = (page: Page, text: string) => page.locator('[data-turn="owner"]').filter({ hasText: text });

/** A browser that never opened Nerva. */
async function freshPage(browser: Browser, baseURL: string) {
  const context = await browser.newContext({ baseURL, serviceWorkers: 'block' });
  const page = await context.newPage();
  await ready(page);
  return page;
}

test('a bookmarked conversation reopens after a refresh and in another browser, and says when it is gone', async ({ page, browser, baseURL }) => {
  await ready(page);
  await page.goto('/v2/chat');
  const ask = async (text: string) => {
    await page.locator('[data-composer]').fill(text);
    await page.locator('[data-composer-send]').click();
    await expect(asked(page, text)).toBeVisible();
    await expect(page.locator('[data-turn="reply"] [data-turn-body]').filter({ hasText: 'The smoke lamp is green.' })).toBeVisible({ timeout: 30_000 });
  };
  await ask('Which lamp belongs to the first conversation?');
  await expect(page).toHaveURL(/\/v2\/chat\?session=[\w-]+&instance=[\w-]+$/);
  const first = address(page);
  await page.locator('[data-composer]').fill('/new');
  await page.locator('[data-composer-send]').click();
  await expect(asked(page, 'first conversation')).toHaveCount(0);
  await ask('Which lamp belongs to the second conversation?');
  const second = address(page);
  expect(second).not.toBe(first);

  for (const reader of [page, await freshPage(browser, baseURL!)]) {
    await reader.goto(first);
    await expect(asked(reader, 'first conversation')).toBeVisible();
    await reader.reload();
    await expect(asked(reader, 'first conversation')).toBeVisible();
    await expect(asked(reader, 'second conversation')).toHaveCount(0);
    expect(address(reader)).toBe(first);
  }

  const id = new URL(first, baseURL).searchParams.get('session')!;
  await page.goto(second);
  await expect(asked(page, 'second conversation')).toBeVisible();
  const deleted = await page.evaluate(async session => {
    const csrf = (await (await fetch('/api/auth/session')).json()).csrf_token;
    return (await fetch(`/sessions/${session}?confirm=DELETE`, { method: 'DELETE', headers: csrf ? { 'X-CSRF-Token': csrf } : {} })).status;
  }, id);
  expect(deleted).toBe(200);
  const later = await freshPage(browser, baseURL!);
  await later.goto(first);
  await expect(later.getByText('This chat is no longer available.')).toBeVisible();
  await expect(later.locator('[data-turn]')).toHaveCount(0);
  expect(address(later)).toBe(first);
});
