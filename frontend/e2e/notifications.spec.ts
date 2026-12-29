/* H181 — click a notification action and return to the correct session once, in Chromium with the
   shipped service worker, on the real hub of this lane (playwright.deep-links.config.ts). Playwright
   cannot press a notification of the operating system, so the worker is handed the event a press
   raises, with the notification that the page really showed. */
import { expect, test, type BrowserContext, type Page, type Worker } from '@playwright/test';

// The headless shell refuses every notification; the full browser, headless too, shows them.
test.use({ channel: 'chromium', serviceWorkers: 'allow', permissions: ['notifications'] });

declare global { interface Window { __away?: boolean } }

const ready = (context: BrowserContext) => context.addInitScript(() => {
  localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1');
  localStorage.setItem('hud.notifications', JSON.stringify({ on: true }));
  const focused = Document.prototype.hasFocus;   // Playwright says that every page has the focus
  Document.prototype.hasFocus = function () { return !window.__away && focused.call(this); };
});
const address = (page: Page) => { const url = new URL(page.url()); return url.pathname + url.search; };
const asked = (page: Page, text: string) => page.locator('[data-turn="owner"]').filter({ hasText: text });

async function ask(page: Page, text: string) {
  await page.locator('[data-composer]').fill(text);
  await page.locator('[data-composer-send]').click();
  await expect(asked(page, text).locator('xpath=following-sibling::*[1][@data-turn="reply"]')
    .getByText('The smoke lamp is green.')).toBeVisible({ timeout: 30_000 });
}
/** A tab on a conversation of its own. */
async function conversation(context: BrowserContext, question: string) {
  const page = await context.newPage();
  await page.goto('/v2/chat');
  await expect(page.locator('[data-composer]')).toBeVisible();
  await page.waitForFunction(() => navigator.serviceWorker.ready.then(() => true));
  await page.locator('[data-composer]').fill('/new');
  await page.locator('[data-composer-send]').click();
  await expect(page.getByText('Started a new conversation.')).toBeVisible();
  await ask(page, question);
  await expect(page).toHaveURL(/\?session=[\w-]+&instance=[\w-]+$/);
  return { page, address: address(page) };
}
const shown = (page: Page) => page.evaluate(async () => (await (await navigator.serviceWorker.ready).getNotifications())
  .map(note => ({ title: note.title, body: note.body, tag: note.tag })));
/** Presses the one notification `times` times. */
const press = (worker: Worker, action: string, times: number) => worker.evaluate(async ([name, count]) => {
  const scope = self as any;
  const [note] = await scope.registration.getNotifications();
  for (let i = 0; i < Number(count); i++) scope.dispatchEvent(new scope.NotificationEvent('notificationclick', { notification: note, action: name }));
}, [action, times] as const);

test('a press on "Open the conversation" returns to its own conversation once, in its tab or in a new one', async ({ context, baseURL }) => {
  test.setTimeout(180_000);
  await ready(context);
  const alpha = await conversation(context, 'Which lamp is the alpha lamp?');
  const beta = await conversation(context, 'Which lamp is the beta lamp?');
  expect(alpha.address).not.toBe(beta.address);
  expect(await shown(alpha.page)).toEqual([]);   // the owner was looking

  await alpha.page.evaluate(() => { window.__away = true; });
  await ask(alpha.page, 'And its secret colour?');
  await expect.poll(() => shown(alpha.page)).toHaveLength(1);
  const [note] = await shown(alpha.page);
  expect(note.title).toBe('A reply is ready');
  expect(JSON.stringify(note)).not.toMatch(/secret|green/);

  await alpha.page.locator('[data-frame="masthead"] a[data-area="work"]').click();
  await expect(alpha.page).toHaveURL(/\/v2\/work$/);
  const [worker] = context.serviceWorkers();
  const writes: string[] = [];
  context.on('request', request => { if (request.method() !== 'GET' && !request.url().includes('analytics')) writes.push(request.url()); });
  const entries = await alpha.page.evaluate(() => history.length);
  await press(worker, 'chat', 3);
  await expect.poll(() => address(alpha.page)).toBe(alpha.address);
  await expect(asked(alpha.page, 'secret colour')).toBeVisible();
  expect(await alpha.page.evaluate(() => history.length)).toBe(entries + 1);
  expect(address(beta.page)).toBe(beta.address);
  await expect(asked(beta.page, 'alpha lamp')).toHaveCount(0);
  expect(context.pages()).toHaveLength(2);
  expect(await shown(beta.page)).toEqual([]);
  expect(writes).toEqual([]);

  // Its tab is closed before the press: a new window opens on it, and the other tab stays as it is.
  await ask(alpha.page, 'And its other secret?');
  await expect.poll(() => shown(beta.page)).toHaveLength(1);
  await alpha.page.close();
  // A press lets the worker open a window; an event made by a test does not, so the call is recorded.
  await worker.evaluate(() => { const scope = self as any; scope.__opened = [];
    scope.clients.openWindow = async (url: string) => { scope.__opened.push(url); return null; }; });
  writes.length = 0;
  await press(worker, 'chat', 2);
  await expect.poll(() => worker.evaluate(() => (self as any).__opened)).toEqual([baseURL + alpha.address]);
  const returned = await context.newPage();
  await returned.goto((await worker.evaluate(() => (self as any).__opened))[0]);
  await expect(asked(returned, 'other secret')).toBeVisible();
  await expect(asked(returned, 'beta lamp')).toHaveCount(0);
  expect(address(beta.page)).toBe(beta.address);
  expect(writes).toEqual([]);
});

test('the test button in Personalisation shows a notification whose press comes back to that page', async ({ context }) => {
  await ready(context);
  const page = await context.newPage();
  await page.goto('/v2/console/appearance');
  await page.waitForFunction(() => navigator.serviceWorker.ready.then(() => true));
  await page.getByRole('button', { name: 'Send a test' }).click();
  await expect(page.getByText('The test was handed to this browser.')).toBeVisible();
  await expect.poll(async () => (await shown(page)).map(note => note.title)).toEqual(['Notifications work']);
  await page.locator('[data-frame="masthead"] a[data-area="work"]').click();
  await expect(page).toHaveURL(/\/v2\/work$/);
  await press(context.serviceWorkers()[0], 'settings', 1);
  await expect(page).toHaveURL(/\/v2\/console\/appearance$/);
});
