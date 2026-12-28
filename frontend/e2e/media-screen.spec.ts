/* H535: one real device of the Media Director, end to end. The page, its player, the hub, the approval queue and
   the worker are the real ones; the "device" is this browser. */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';

const folder = () => readFileSync(fileURLToPath(new URL('.results/screen-hub-folder.txt', import.meta.url)), 'utf8');
type Player = { src: string; at: number; paused: boolean; tag: string } | null;
const player = (page: Page): Promise<Player> => page.evaluate(() => {
  const el = document.querySelector('#stage > *') as any;
  return el && { src: el.currentSrc, at: el.currentTime ?? 0, paused: el.paused ?? false, tag: el.tagName };
});

/** Accept the card and wait until the hub has run it; the worker looks every 15 seconds. */
async function approved(api: APIRequestContext, asked: any) {
  expect(asked, JSON.stringify(asked)).toMatchObject({ status: 'queued' });
  const card = `/autonomy/tasks/${asked.task_id}`;
  expect((await api.post(`${card}/decision`, { data: { action: 'accept' } })).ok()).toBe(true);
  let result: any = null;
  await expect.poll(async () => {
    const { tasks } = await (await api.get('/autonomy/tasks?limit=50')).json();
    const task = tasks.find((one: any) => one.id === asked.task_id);
    result = task?.result;
    return task?.status;
  }, { timeout: 90_000, intervals: [500] }).toMatch(/^(done|failed|completed)$/);
  return result;
}
const present = async (api: APIRequestContext, target: string, file: string, more = {}) =>
  (await api.post('/api/media/present', { data: { content: { type: 'local', value: join(folder(), file) }, target, ...more } })).json();

test('a paired browser plays what was approved, takes an announcement and goes back to its place', async ({ page, context }) => {
  test.setTimeout(420_000);
  const api = page.request;
  await api.put('/api/admin/settings/system', { data: { values: { autonomy_tick: 15 } } });

  // The owner's page gives the code; the device's page takes it.
  await context.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto('/v2/console/media-director', { waitUntil: 'domcontentloaded' });
  await page.getByLabel('screen name').fill('Kitchen tablet');
  await page.getByLabel('screen room').fill('kitchen');
  await page.getByRole('button', { name: 'add a screen' }).click();
  const code = (await page.getByText(/^[A-Z2-9]{4}-[A-Z2-9]{4}$/).textContent())!;
  const screen = await context.newPage();
  const problems: string[] = [];
  screen.on('console', (line) => { if (/Content Security Policy/i.test(line.text())) problems.push(line.text()); });
  screen.on('pageerror', (error) => problems.push(error.message));
  // The browser of a TV that is a few years old has none of these.
  await screen.addInitScript(() => {
    delete (AbortSignal as any).timeout;
    delete (Element.prototype as any).replaceChildren;
  });
  await screen.goto('/screen');
  await screen.getByLabel('Code').fill('AAAA-AAAA');
  await screen.getByRole('button', { name: 'Use this screen' }).click();
  await expect(screen.getByRole('status')).toContainText('This code is wrong');
  await screen.getByLabel('Code').fill(code.toLowerCase());
  await screen.getByRole('button', { name: 'Use this screen' }).click();
  await expect(screen.getByRole('status')).toHaveText('Ready: Kitchen tablet. Leave this page open.');
  await expect(page.getByText('nothing playing')).toBeVisible();

  // A song, for which the player's clock is the proof.
  const song = await approved(api, await present(api, 'kitchen-tablet', 'song.wav'));
  expect(song).toMatchObject({ status: 'ok', verified: true });
  const first = (await player(screen))!;
  expect(first).toMatchObject({ tag: 'AUDIO', paused: false });
  await expect.poll(async () => (await player(screen))!.at).toBeGreaterThan(first.at + 1);

  // Etiquette: an ordinary request does not cut in, an urgent one does, and it is heard to its end.
  expect(await present(api, 'kitchen-tablet', 'notice.wav')).toMatchObject({ status: 'refused', reason: 'session_etiquette' });
  const asked = await present(api, 'kitchen-tablet', 'notice.wav', { mode: 'announce', urgency: 'high' });
  const notice = approved(api, asked);
  let cut = 0;
  await expect.poll(async () => { const now = await player(screen); if (now?.src === first.src) cut = now.at; return now?.src; },
    { timeout: 90_000, intervals: [50] }).not.toBe(first.src);
  expect(await notice).toMatchObject({ status: 'ok', verified: true });
  await expect.poll(() => player(screen)).toBeNull();               // over: the screen is empty again

  // Back to the song, where it was cut.
  const back = await approved(api, await (await api.post('/api/media/restore/kitchen-tablet')).json());
  expect(back).toMatchObject({ status: 'ok', restored: 'previous_session', verified: true });
  const again = (await player(screen))!;
  expect(again).toMatchObject({ tag: 'AUDIO', paused: false });
  expect(again.at).toBeGreaterThan(cut - 2.5);
  expect(again.at).toBeLessThan(cut + 12);
  await expect.poll(async () => (await player(screen))!.at).toBeGreaterThan(again.at + 0.5);

  // The page is opened anew: the song goes on, not from its beginning.
  const before = (await player(screen))!.at;
  await screen.reload();
  await screen.getByRole('button', { name: 'Start this screen' }).click({ timeout: 4000 }).catch(() => {});
  await expect.poll(async () => (await player(screen))?.at ?? 0).toBeGreaterThan(before - 3);

  // A file that is no sound says so, and the song stays.
  const broken = await approved(api, await present(api, 'kitchen-tablet', 'broken.wav', { urgency: 'high' }));
  expect(broken).toMatchObject({ status: 'failed', reason: 'screen_cannot_play_it' });
  expect(await player(screen)).toMatchObject({ tag: 'AUDIO', paused: false });

  // A picture, for three seconds.
  const shown = await approved(api, await present(api, 'kitchen-tablet', 'plan.png', { mode: 'show', urgency: 'high', duration_seconds: 3 }));
  expect(shown).toMatchObject({ status: 'ok', verified: true });
  await expect.poll(() => player(screen), { timeout: 8000 }).toBeNull();
  expect(problems).toEqual([]);
});
