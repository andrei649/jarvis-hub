/* SW-01: a person with an old tab sees that the versions differ and what to do about it, and keeps
   the draft. Nothing is stubbed: the hub runs from a disposable clone that is updated on disk under
   it, stopped and started again (support/runtime_mismatch_hub.py). */
import { spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { dirname, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { PORT } from '../playwright.runtime-mismatch.config';

const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');
type Build = { entry: string; revision: string };

/** The trial's installation: one command a line, one answer a line. */
class Installation {
  private readonly child: ChildProcess;
  private readonly answers: AsyncIterator<string>;
  private log = '';

  constructor() {
    this.child = spawn(python, ['frontend/e2e/support/runtime_mismatch_hub.py', String(PORT)],
      { cwd: resolve(dirname(fileURLToPath(import.meta.url)), '../..'), stdio: ['pipe', 'pipe', 'pipe'] });
    this.child.stderr!.on('data', (chunk: Buffer) => { this.log = (this.log + chunk.toString('utf-8')).slice(-8000); });
    this.child.stdin!.on('error', () => { /* it ended: the missing answer says so, with its log */ });
    this.answers = createInterface({ input: this.child.stdout! })[Symbol.asyncIterator]();
  }

  async ask(command: 'start' | 'update' | 'stop'): Promise<Build> {
    this.child.stdin!.write(command + '\n');
    const answer = await this.answers.next();
    if (answer.done) throw new Error(`the trial's hub ended at "${command}":\n${this.log}`);
    return JSON.parse(answer.value) as Build;
  }

  async discard(): Promise<void> {
    if (this.child.exitCode !== null || this.child.signalCode !== null) return;
    const gone = once(this.child, 'exit');
    this.child.stdin!.end();
    await gone;
  }
}

let place: Installation;
test.beforeAll(() => { place = new Installation(); });
test.afterAll(async () => { await place?.discard(); });

const DRAFT = 'A long question\nthat is not sent yet';
const RESTART = 'On-disk code differs from the running backend. Restart the backend when ready.';
const RELOAD = 'The served UI differs from the loaded UI. Finish or copy your draft, then reload this tab when ready.';
const OFFLINE = 'Backend offline. Start or reconnect the backend, then return here. Keep this tab and your draft.';

/** The page asks the hub how it is about twice a minute, so a stop or a start shows within that. */
const NEXT_POLL = { timeout: 60_000 };

const composer = (page: Page) => page.locator('[data-composer]').first();
const footer = (page: Page) => page.locator('.n-runfoot__runtime-button');
const panel = (page: Page) => page.locator('.n-runfoot__runtime-panel');
const differ = (page: Page) => footer(page).getByRole('status', { name: 'Versions differ' });
const row = (page: Page, name: string) => panel(page).locator('dt', { hasText: new RegExp(`^${name}$`) }).locator('xpath=following-sibling::dd[1]');

test('an old tab says that the versions differ and what to do, and keeps the draft', async ({ page }) => {
  const before = await place.ask('start');
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
  await page.goto('/v2/chat', { waitUntil: 'domcontentloaded' });
  await composer(page).fill(DRAFT);
  await expect(footer(page)).toContainText('studio');          // the first reading has arrived: nothing differs
  await expect(differ(page)).toHaveCount(0);
  // Only this document has it: a tab that reloaded by itself would come back without it.
  await page.evaluate(() => { (window as unknown as { sameTab?: boolean }).sameTab = true; });
  const same = () => page.evaluate(() => (window as unknown as { sameTab?: boolean }).sameTab === true);

  // The checkout is updated under the running hub and the open tab. The person opens the version at once.
  const after = await place.ask('update');
  expect(after.entry).not.toBe(before.entry);
  expect(after.revision).not.toBe(before.revision);
  await footer(page).click();
  await expect(panel(page)).toContainText(RESTART);
  await expect(panel(page)).toContainText(RELOAD);
  await expect(differ(page)).toBeVisible();
  await expect(row(page, 'Loaded UI')).toHaveText(before.entry);
  await expect(row(page, 'Served UI')).toHaveText(after.entry);
  await expect(row(page, 'Backend startup revision')).toHaveText(before.revision);
  await expect(row(page, 'On-disk revision')).toHaveText(after.revision);
  await expect(composer(page)).toHaveValue(DRAFT);

  // The hub is stopped: the panel says how to recover, and the draft stays.
  await place.ask('stop');
  await expect(panel(page)).toContainText(OFFLINE, NEXT_POLL);
  await expect(differ(page)).toHaveCount(0);                    // nothing answers, so nothing is compared
  await expect(composer(page)).toHaveValue(DRAFT);

  // Started again on the same address: the hub is current, the tab still is not.
  await place.ask('start');
  await expect(panel(page)).toContainText(RELOAD, NEXT_POLL);
  await expect(panel(page)).not.toContainText(RESTART);
  await expect(panel(page)).not.toContainText(OFFLINE);
  await expect(differ(page)).toBeVisible();
  await expect(composer(page)).toHaveValue(DRAFT);
  expect(await same()).toBe(true);

  // The person reloads: both warnings are gone, on the new build and the same profile.
  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect(footer(page)).toContainText('studio');
  await footer(page).click();
  await expect(row(page, 'Loaded UI')).toHaveText(after.entry);
  await expect(row(page, 'Served UI')).toHaveText(after.entry);
  await expect(row(page, 'Backend startup revision')).toHaveText(after.revision);
  await expect(row(page, 'On-disk revision')).toHaveText(after.revision);
  await expect(row(page, 'Data profile')).toHaveText('studio');
  await expect(differ(page)).toHaveCount(0);
  await expect(panel(page)).not.toContainText(RESTART);
  await expect(panel(page)).not.toContainText(RELOAD);
  await expect(composer(page)).toBeEditable();
});
