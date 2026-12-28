/* H216, H308, H541 — the preview beside the conversation in a real browser. The file part has nothing stubbed: the hub
   is the one a person runs, killed as a crash ends it and started again on the same address. For the page part the
   answers of the hub's browser are played (Playwright is not part of the hub's environment here); the same with a real
   Chrome behind the hub is tests/test_h308_page_preview_chromium.py. */
import { spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { dirname, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { PORT } from '../playwright.preview.config';

const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');

/** The trial's installation: one command a line, one answer a line. */
class Installation {
  private readonly child: ChildProcess;
  private readonly answers: AsyncIterator<string>;
  private log = '';

  constructor() {
    this.child = spawn(python, ['frontend/e2e/support/preview_hub.py', String(PORT)],
      { cwd: resolve(dirname(fileURLToPath(import.meta.url)), '../..'), stdio: ['pipe', 'pipe', 'pipe'] });
    this.child.stderr!.on('data', (chunk: Buffer) => { this.log = (this.log + chunk.toString('utf-8')).slice(-8000); });
    this.child.stdin!.on('error', () => { /* it ended: the missing answer says so, with its log */ });
    this.answers = createInterface({ input: this.child.stdout! })[Symbol.asyncIterator]();
  }

  async ask(command: 'start' | 'kill' | 'change'): Promise<{ token: string }> {
    this.child.stdin!.write(command + '\n');
    const answer = await this.answers.next();
    if (answer.done) throw new Error(`the trial's hub ended at "${command}":\n${this.log}`);
    return JSON.parse(answer.value) as { token: string };
  }

  async discard(): Promise<void> {
    if (this.child.exitCode !== null || this.child.signalCode !== null) return;
    const gone = once(this.child, 'exit');
    this.child.stdin!.end();
    await gone;
  }
}

let place: Installation;
let token = '';
test.beforeAll(async () => { place = new Installation(); ({ token } = await place.ask('start')); });
test.afterAll(async () => { await place?.discard(); });
test.beforeEach(async ({ page }) => {
  // Both: without a user token the page asks for one in a dialog of the browser, and that takes a key typed meanwhile.
  await page.addInitScript((value) => {
    for (const [key, text] of [['hud.firstrun.dismissed', '1'], ['hud.seen', '1'], ['hud.lang', 'en'], ['hud.admin_token', value], ['hud.user_token', value]]) localStorage.setItem(key, text);
  }, token);
});

const pane = (page: Page) => page.getByRole('complementary', { name: 'Preview' });
/** The pane asks every few seconds, so a stop, a start or a change shows within that. */
const SOON = { timeout: 30_000 };

test('a file beside the conversation is shown again by itself after the hub was killed and started', async ({ page }) => {
  await page.goto('/v2/console/files', { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: 'open photo.png' }).click();
  const picture = page.getByRole('region', { name: 'preview' }).getByRole('img', { name: 'photo.png' });
  await expect.poll(() => picture.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(1);
  await page.getByRole('button', { name: 'open costs.txt' }).click();
  await page.getByRole('button', { name: 'show beside the conversation' }).click();
  await expect(page.locator('[data-composer]').first()).toBeVisible();
  await expect(pane(page).getByText('Water: 90')).toBeVisible();
  await page.evaluate(() => { (window as unknown as { sameTab?: boolean }).sameTab = true; });
  // What the pane tells a restart from a closed page by: one word for each start of the hub.
  const run = async () => (await (await page.request.get('/api/browser/preview', { headers: { 'X-Admin-Token': token } })).json()).hub_run as string;
  const first = await run();
  expect(await run()).toBe(first);

  await place.ask('kill');
  await expect(pane(page).getByText(/Nerva does not answer/)).toBeVisible(SOON);
  await expect(pane(page).getByText('Water: 90')).toBeVisible();              // what it showed last stays
  await place.ask('change');
  await place.ask('start');
  await expect(pane(page).getByText('Water: 120')).toBeVisible(SOON);
  await expect(pane(page).getByText(/Nerva does not answer/)).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { sameTab?: boolean }).sameTab)).toBe(true);
  expect(await run()).toMatch(/^[0-9a-f]{16}$/);
  expect(await run()).not.toBe(first);
  await page.reload({ waitUntil: 'domcontentloaded' });                       // and the tab remembers it
  await expect(pane(page).getByText('Water: 120')).toBeVisible();
});

const SID = 'a'.repeat(32);
const PICTURE = Buffer.from('/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/yQALCAABAAEBAREA/8wABgAQEAX/2gAIAQEAAD8A0s8g/9k=', 'base64');

/** The hub's browser, played: one page, whose words change when the click was approved. */
async function playPage(page: Page) {
  const asked: unknown[] = [];
  let number = 0;
  await page.route(/\/api\/browser\/(?:preview|sessions|tasks)|\/api\/toolrpc\/call/, async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/picture')) return route.fulfill({ contentType: 'image/jpeg', body: PICTURE });
    if (path.endsWith('/text')) return route.fulfill({ json: { text: number > 1 ? 'Paid' : 'Water: 90', next_offset: null, truncated: false } });
    if (path.includes('/tasks/')) { number += 1; return route.fulfill({ json: { found: true, status: 'done', ok: true, steps: 2 } }); }
    if (route.request().method() === 'POST') {
      asked.push(route.request().postDataJSON());
      return path.endsWith('/call') ? route.fulfill({ status: 422, json: { ok: false, reason: 'approval_required', task_id: 7 } })
        : route.fulfill({ status: 202, json: { task_id: 8 } });
    }
    return route.fulfill({ json: { available: true, reason: '', sites: ['example.com'], hub_run: 'one', pages: number ? [{
      id: SID, kind: 'session', agent: 'jarvis', title: 'Water bill', address: 'https://example.com/bill', address_cut: false, picture: true, number,
      taken_at: 1_800_000_000, seen_generation: 1, text_chars: 9, ended: '', generation: 1, active: false, paused: false, dialog: null, expires_in: 200,
      hosts: ['example.com'], refs: [{ ref: '@e1', role: 'button', name: 'Pay' }] }] : [] } });
  });
  return asked;
}

for (const [width, height, beside] of [[1440, 900, true], [390, 844, false]] as const) {
  test(`a page is opened, read, used and put away with the keyboard at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const asked = await playPage(page);
    await page.goto('/v2/chat', { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: 'Preview' }).focus();
    await page.keyboard.press('Enter');
    await expect(pane(page)).toBeVisible();
    const talk = (await page.locator('.n-chatpage__talk').boundingBox())!;
    const box = (await pane(page).boundingBox())!;
    if (beside) expect(box.x).toBeGreaterThanOrEqual(talk.x + talk.width);
    else expect([box.x, box.y, box.width]).toEqual([0, 0, width]);

    await pane(page).getByLabel('Open a page').focus();
    await page.keyboard.type('example.com/bill');
    await page.keyboard.press('Enter');
    await expect(pane(page).getByRole('img', { name: /Water bill/ })).toBeVisible();
    await pane(page).getByRole('button', { name: 'Read the words' }).press('Enter');
    await expect(pane(page).getByText('Water: 90')).toBeVisible();
    await pane(page).getByLabel('Element').focus();
    await page.keyboard.press('ArrowDown');
    await pane(page).getByRole('button', { name: 'Click it' }).press('Enter');
    await expect(pane(page).getByText('Paid')).toBeVisible();
    expect(asked).toEqual([
      { tool: 'browser_run', args: { mode: 'start', steps: [{ action: 'navigate', url: 'https://example.com/bill' }, { action: 'snapshot' }] } },
      { steps: [{ action: 'click', ref: '@e1' }, { action: 'snapshot' }], expected_generation: 1 }]);

    const found = await new AxeBuilder({ page }).include('#n-preview').analyze();
    expect(found.violations.filter((one) => one.impact === 'serious' || one.impact === 'critical').map((one) => one.id)).toEqual([]);
    expect(await pane(page).evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    if (process.env.PREVIEW_SHOTS) await page.screenshot({ path: `${process.env.PREVIEW_SHOTS}/preview-${width}.png` });
    await pane(page).getByRole('button', { name: 'Hide the preview' }).focus();
    await page.keyboard.press('Escape');
    await expect(pane(page)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Preview/ })).toBeFocused();
  });
}
