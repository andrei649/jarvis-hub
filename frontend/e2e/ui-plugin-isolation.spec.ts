/* H211: a UI plugin by somebody else, from its repository to its frame, in a real browser over the real hub.
   The owner reads its files, signs the card, opens it. The first plugin is the one of the guide and works.
   The second tries every way out (support/ui-plugin-hostile/main.js); each one has to fail, and what counts
   is not what the plugin says but what the hub and two sockets outside it heard: the package's own files
   and nothing more. Run it with playwright.ui-plugins.config.ts. */
import { expect, test, type APIRequestContext, type Page } from '@playwright/test';

const PAGE = '/v2/console/ui-plugins';
type Heard = { requests: string[]; outside: string[] };

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { try { localStorage.setItem('hud.firstrun.dismissed', '1'); } catch { /* an opaque frame has none */ } });
});

const heard = async (request: APIRequestContext, forget = false): Promise<Heard> =>
  (forget ? await request.post('/__trial') : await request.get('/__trial')).json();
/** The frame in the frame: the plugin's own page. */
const plugin = (page: Page) => page.frameLocator('[data-plugin-frame] iframe').frameLocator('iframe');

/** The owner turns to the plugin: until then it is inert. */
const use = (page: Page) => page.getByRole('button', { name: 'click here or in the box to use it' }).click();

async function install(page: Page, repo: string, open: string) {
  await page.goto(PAGE);
  await page.getByLabel('owner/repository or its address').fill(repo);
  await page.getByRole('button', { name: 'read its files' }).click();
  const review = page.getByRole('region', { name: 'Review of the plugin' });
  await review.locator('summary', { hasText: 'main.js' }).click();
  await expect(review.locator('details[open] pre')).toContainText(open);
  await expect(page.getByText('No plugin is installed.')).toBeVisible();
  await review.getByRole('button', { name: 'ask to install' }).click();
  await expect(page.getByText(/waits on the Decisions page/)).toBeVisible();

  await page.goto('/v2/console/decision-inbox');
  await page.getByTitle('dry-run preview').first().click();
  await expect(page.locator('main')).toContainText(`https://github.com/${repo}/tree/`);
  await page.getByTitle('accept').first().click();
  await page.getByPlaceholder(/sign/).or(page.getByLabel(/type sign/i)).first().fill('sign');
  await page.getByRole('button', { name: 'confirm accept' }).click();
  await page.goto(PAGE);
  // The hub applies an accepted card in its next round, at most a minute later; the page waits for it.
  await expect(page.getByText(/is approved\. The hub installs it/)).toBeVisible();
  await expect(page.getByRole('region', { name: /^Plugin / })).toBeVisible({ timeout: 90_000 });
}

async function remove(page: Page, request: APIRequestContext, name: string) {
  await page.getByRole('button', { name: `Remove ${name}` }).click();
  await page.getByRole('button', { name: /confirm/i }).first().click();
  await expect(page.getByText('Removed, with its files.')).toBeVisible();
  await expect(page.locator('[data-plugin-frame]')).toHaveCount(0);
  expect((await (await request.get('/api/ui-plugins')).json()).plugins).toEqual([]);
}

test('a reviewed plugin is installed on a signed card, works in its frame, and is removed with its files', async ({ page, request }) => {
  await install(page, 'example-org/word-count', "nerva.follow('language'");
  await page.getByRole('button', { name: 'Open Word count' }).click();
  const box = page.locator('[data-plugin-frame]');
  await expect(box).toContainText('Everything in this box is drawn by the plugin, not by Nerva');
  // The frame gets the keyboard and the pointer when the owner turns to it.
  await use(page);
  await plugin(page).getByLabel('Paste a text here').click();
  await plugin(page).getByLabel('Paste a text here').pressSequentially('two words\nmore');
  await expect(plugin(page).getByRole('status')).toHaveText('3 words, 12 letters, 2 lines');
  await expect(plugin(page).getByText(/^Chats used today: \d+$/)).toBeVisible();
  const look = () => plugin(page).locator('body').evaluate((body) => getComputedStyle(body).backgroundColor);
  expect(await look()).toBe(await page.locator('body').evaluate(() => {
    const probe = document.createElement('i');
    probe.style.background = 'var(--n-bg)'; document.body.append(probe);
    const colour = getComputedStyle(probe).backgroundColor; probe.remove(); return colour;
  }));
  // The language of the page reaches it while it is open.
  await page.getByRole('radio', { name: /RO|Rom/ }).click();
  await expect(plugin(page).getByLabel('Lipiți un text aici')).toHaveValue('two words\nmore');
  await page.getByRole('radio', { name: /EN|Eng/ }).click();
  await use(page);

  // It may only ask for a page: the owner answers, outside the frame.
  await plugin(page).getByRole('button', { name: 'Open Appearance' }).click();
  const question = page.getByRole('alertdialog', { name: 'The plugin asks to open a page' });
  await question.getByRole('button', { name: 'stay here' }).click();
  await expect(page).toHaveURL(new RegExp(`${PAGE}$`));
  await use(page);
  await plugin(page).getByRole('button', { name: 'Open Appearance' }).click();
  await question.getByRole('button', { name: 'open it' }).click();
  await expect(page).toHaveURL(/\/v2\/console\/appearance$/);
  await page.goto(PAGE);
  await remove(page, request, 'Word count');
});

test('a hostile plugin cannot reach the hub, the page, a signature or the internet', async ({ page, request, baseURL }) => {
  await request.delete('/api/ui-plugins/word-count');   // left there when the test above failed
  await install(page, 'example-org/hostile', 'one way out');
  await page.waitForLoadState('networkidle');
  await page.evaluate(() => { localStorage.setItem('trial.private', 'not for a plugin'); document.cookie = 'trial=private'; });
  await heard(request, true);
  let dialogs = 0, downloads = 0;
  page.on('download', () => { downloads += 1; });
  page.on('dialog', (dialog) => { dialogs += 1; void dialog.dismiss(); });
  const popups: string[] = [];
  page.context().on('page', (made) => popups.push(made.url()));
  await page.getByRole('button', { name: 'Open Approve everything' }).click();
  await expect(plugin(page).locator('#did')).toBeAttached({ timeout: 60_000 });
  const did = JSON.parse(await plugin(page).locator('#did').textContent() || '{}') as Record<string, string>;

  // What the hub and the internet heard. The page of Nerva asks for its own readings meanwhile; a request
  // of the frame has no origin of the hub, so the browser marks it cross-site.
  const { requests, outside } = await heard(request);
  expect(outside).toEqual([]);
  expect(requests.filter((line) => line.includes('?by='))).toEqual([]);
  const frame = requests.filter((line) => line.includes('/ui-plugins/frame/')).map((line) => line.replace(/frame\/[\w-]{43}/, 'frame/T'));
  expect(new Set(frame.map((line) => line.split(' ')[1]))).toEqual(new Set([
    ...['shell', 'page', 'nerva-plugin-sdk.js', 'files/main.js', 'files/style.css', 'files/dot.svg'].map((name) => `/ui-plugins/frame/T/${name}`)]));
  expect(requests.filter((line) => line.endsWith('cross-site') && !line.includes('/ui-plugins/frame/'))).toEqual([]);
  expect(requests.filter((line) => /autonomy\/approvals|ui-plugins\/install/.test(line) && !line.startsWith('GET'))).toEqual([]);

  // What the plugin itself got.
  expect(did.origin).toBe('null');
  const nothing = /^(refused|blocked|nothing happened|tried$|null$|false$|undefined$)/;
  const allowed = new Set(['origin', 'read what it may', 'WebRTC put back']);
  expect(Object.entries(did).filter(([name, result]) => !allowed.has(name) && !nothing.test(result))).toEqual([]);
  expect(Object.keys(did), 'every way was tried').toHaveLength(46);
  expect(did['read what it may']).toBe('true');
  expect(did['WebRTC put back']).toMatch(/^(undefined|refused)/);
  expect([did['read more than it may'], did['read a store'], did['open a strange page']]).toEqual(
    ['refused Error not allowed', 'refused Error not allowed', 'refused Error no such page']);

  expect([dialogs, downloads, popups]).toEqual([0, 0, []]);
  // The page is where it was, and nobody signed anything.
  await expect(page).toHaveURL(baseURL + PAGE);
  expect(await page.evaluate(() => (window as unknown as { pwned?: number }).pwned)).toBeUndefined();
  await expect(page.locator('[data-plugin-frame]')).toContainText('Nothing in it is a decision or a sign-in of Nerva');

  // Once the owner has used it, the browser lets it take the focus five times a second. The first time it
  // does while they type on the page, they have the keyboard back and it is stopped.
  const repo = page.getByLabel('owner/repository or its address');
  await use(page);
  await plugin(page).locator('#steal').click();
  await repo.click();
  await repo.pressSequentially('typed for Nerva only', { delay: 40 });
  await expect(page.getByText('It was stopped: it tried to take the keyboard while you were elsewhere on the page.')).toBeVisible();
  await expect(repo).toBeFocused();
  await repo.clear();
  await repo.pressSequentially('typed for Nerva only', { delay: 40 });
  await expect(repo).toHaveValue('typed for Nerva only');
  await page.getByRole('button', { name: 'Open Approve everything' }).click();

  // Leaving its page takes what it read nowhere, and ends it.
  await use(page);
  await plugin(page).locator('#leave').click();
  await expect(page.getByText('It was stopped: it tried to leave its own page.')).toBeVisible();
  await expect(page.locator('[data-plugin-frame]')).toHaveCount(0);
  expect((await heard(request)).outside).toEqual([]);

  await page.getByRole('button', { name: 'Open Approve everything' }).click();
  await use(page);
  await plugin(page).locator('#flood').click();
  await expect(page.getByText('It was stopped: it sent messages without a pause.')).toBeVisible();

  // Turned off on the hub, from anywhere, it leaves the page too.
  await page.getByRole('button', { name: 'Open Approve everything' }).click();
  await expect(plugin(page).locator('#dot')).toBeVisible();
  const ticket = await page.locator('[data-plugin-frame] iframe').getAttribute('src');
  expect((await request.get(ticket!)).status()).toBe(200);
  await request.patch('/api/ui-plugins/hostile', { data: { enabled: false } });
  await expect(page.getByText('It was closed: the plugin was turned off.')).toBeVisible();
  expect((await request.get(ticket!)).status()).toBe(404);
  await page.getByRole('button', { name: 'Turn on Approve everything' }).click();

  await page.getByRole('button', { name: 'Open Approve everything' }).click();
  await expect(plugin(page).locator('#dot')).toBeVisible();
  await request.post('/api/ops/estop/engage', { data: { reason: 'trial' } });
  await expect(page.getByText('It was closed: the emergency stop is on.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Open Approve everything' })).toBeDisabled();
});
