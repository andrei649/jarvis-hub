/* SW-03: one piece of work goes on through a Stop, a hub that is killed and a model that is gone.
   Nothing is stubbed: the hub is the one a person runs, in a disposable clone on a named throwaway
   profile, and it is ended as a crash ends it (support/sw03_hub.py). Two witnesses are not Nerva's
   own word: the model server, which lists every request it received, and the hub's interpreter,
   which writes down everything that would leave the machine. */
import { spawn, type ChildProcess } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { PORT } from '../playwright.sw03.config';

const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');
type Outgoing = { event: string; host: string; pid: number };
/** What the model server was asked, how many requests of another kind it got (embeddings), and what left the machine. */
type Seen = { questions: string[]; others: number; outgoing: Outgoing[] };

/** The trial's installation: one command a line, one answer a line. */
class Installation {
  private readonly child: ChildProcess;
  private readonly answers: AsyncIterator<string>;
  private log = '';

  constructor() {
    this.child = spawn(python, ['frontend/e2e/support/sw03_hub.py', String(PORT)],
      { cwd: resolve(dirname(fileURLToPath(import.meta.url)), '../..'), stdio: ['pipe', 'pipe', 'pipe'] });
    this.child.stderr!.on('data', (chunk: Buffer) => { this.log = (this.log + chunk.toString('utf-8')).slice(-8000); });
    this.child.stdin!.on('error', () => { /* it ended: the missing answer says so, with its log */ });
    this.answers = createInterface({ input: this.child.stdout! })[Symbol.asyncIterator]();
  }

  async ask<T = object>(command: 'start' | 'kill' | 'model off' | 'model on' | 'seen'): Promise<T> {
    this.child.stdin!.write(command + '\n');
    const answer = await this.answers.next();
    if (answer.done) throw new Error(`the trial's hub ended at "${command}":\n${this.log}`);
    return JSON.parse(answer.value) as T;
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

const FILE = { name: 'costs.txt', text: 'rent: 1200\nfood: 450\n' };
const LATER = { name: 'water-bill.txt', text: 'water: 90\n' };
const QUESTION = 'Add up the costs in this file';
const SLOW = 'Write slowly about the year ahead';
const [FIRST, SECOND] = ['Which cost is the largest?', 'Which cost could be smaller?'];
const DRAFT = 'A question\nthat is not finished';
const LAST = 'Is there anything left to pay?';
const PASSPHRASE = 'synthetic-recovery-passphrase-2026';
/** The hub fetches its tokenizer's word list once per start, before the first answer. The trial
    refuses it and the hub estimates instead. Nothing of a conversation is in that request. */
const TOKENIZER_WORDS = 'openaipublic.blob.core.windows.net';

const composer = (page: Page) => page.locator('[data-composer]').first();
const send = (page: Page) => page.locator('[data-composer-send]').first();
const held = (page: Page) => page.locator('[data-staged="held-followups"]');
const transcript = (page: Page) => page.locator('[data-transcript]');
const asked = (page: Page) => transcript(page).locator('[data-turn="owner"] [data-turn-body]');
const replies = (page: Page) => transcript(page).locator('[data-turn="reply"]');

async function option(page: Page, name: string): Promise<void> {
  await page.getByRole('button', { name: 'Options', exact: true }).click();
  await page.getByRole('button', { name, exact: true }).click();
}

async function attach(page: Page, file: { name: string; text: string }): Promise<void> {
  await page.getByRole('button', { name: 'Attach', exact: true }).click();
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'),
    page.getByRole('button', { name: 'Attach document' }).click()]);
  await chooser.setFiles({ name: file.name, mimeType: 'text/plain', buffer: Buffer.from(file.text) });
  await page.getByRole('button', { name: 'Attach shown text' }).click();
  await page.getByRole('button', { name: 'Done reviewing' }).click();
  await page.keyboard.press('Escape');   // the menu that waited behind the review
}

/** The board as a file, from the Workshop page as a person saves it. */
async function exported(page: Page): Promise<Buffer> {
  await page.getByText('Import or export a board', { exact: true }).click();
  await page.getByRole('button', { name: 'Preview copy' }).click();
  const [download] = await Promise.all([page.waitForEvent('download'),
    page.getByRole('button', { name: 'Choose destination and save' }).click()]);
  return readFile((await download.path())!);
}

test('a piece of work outlives a Stop, a killed hub and a missing model, and nothing is sent by itself', async ({ context }) => {
  const { token } = await place.ask<{ token: string }>('start');
  const headers = { 'X-Admin-Token': token };
  await context.addInitScript(value => {
    for (const [key, text] of [['hud.firstrun.dismissed', '1'], ['hud.seen', '1'], ['hud.admin_token', value], ['hud.user_token', value]])
      localStorage.setItem(key, text);
    // A test browser has nobody to choose a folder: the page saves the file as an ordinary download.
    Object.defineProperty(window, 'showSaveFilePicker', { value: undefined, configurable: true });
  }, token);
  const contacted = new Set<string>();   // by the pages themselves
  context.on('request', request => { if (/^(https?|wss?):/.test(request.url())) contacted.add(new URL(request.url()).host); });
  const read = async (path: string) => (await context.request.get(`http://127.0.0.1:${PORT}${path}`, { headers })).json();
  const history = async () => (await read('/memory')).turns as Array<{ role: string; content: string }>;
  const seen = () => place.ask<Seen>('seen');

  // The hub could use a cloud model: both made-up keys count as configured, and no setting forbids it.
  const cloud = (await read('/api/admin/llm/builtin-models')).providers as Array<{ provider: string; configured: boolean }>;
  expect(cloud.filter(row => row.configured).map(row => row.provider).sort()).toEqual(['anthropic', 'gemini']);

  let page = await context.newPage();
  await page.goto('/v2/chat', { waitUntil: 'domcontentloaded' });
  await expect(composer(page)).toBeEditable();

  // A local question about a file: the answer has the sum, so the model read it.
  await attach(page, FILE);
  await composer(page).fill(QUESTION);
  await send(page).click();
  await expect(replies(page).last()).toContainText('Total: 1650');

  // The answer becomes a card, is corrected there and leaves as a file.
  await page.getByRole('button', { name: 'More actions for this reply' }).click();
  await page.getByRole('button', { name: 'Open reply in Workshop' }).click();
  await page.getByPlaceholder(/^Board title/).fill('Household');
  await page.getByRole('button', { name: 'Create board' }).click();
  await page.getByRole('button', { name: 'Add to Household' }).click();
  await page.getByRole('button', { name: 'Edit source' }).click();
  const source = page.getByRole('textbox', { name: /^Edit source: / });
  const original = await source.inputValue();
  expect(original).toContain('Total: 1650');
  const corrected = `${original}\n\nChecked by hand: 1650 lei, în total.`;
  await source.fill(corrected);
  await page.getByRole('button', { name: 'Save new version' }).click();
  await expect(source).toHaveCount(0);
  const file = await exported(page);
  const envelope = JSON.parse(file.toString('utf8'));
  const contents = (cards: Array<{ versions: Array<{ content: string }> }>) => cards.map(card => card.versions.map(version => version.content));
  expect(contents(envelope.payload.board.cards)).toEqual([[original, corrected]]);
  const [{ id: board }] = (await read('/api/workshop/boards')).boards;
  const saved = (await read(`/api/workshop/boards/${board}`)).board;
  expect(contents(saved.cards)).toEqual([[original, corrected]]);

  // Back in the chat: a slow answer, two more questions that wait, an unfinished one with a file.
  await page.goBack();
  await expect(composer(page)).toBeEditable();
  await option(page, 'Hold follow-ups');
  await page.keyboard.press('Escape');
  await option(page, 'Save interrupted text to this hub');
  await page.keyboard.press('Escape');
  await option(page, 'Recover unsent text');
  await page.getByLabel('Local passphrase').fill(PASSPHRASE);
  await page.getByRole('button', { name: 'Start saving' }).click();
  await expect(page.getByRole('button', { name: 'Stop saving and keep copy' })).toBeEnabled();
  await page.getByRole('dialog', { name: 'Recover unsent text' }).getByRole('button', { name: 'Close' }).click();
  await composer(page).fill(SLOW);
  await send(page).click();
  await expect(replies(page).last()).toContainText('word3 ');
  for (const text of [FIRST, SECOND]) {
    await composer(page).fill(text);
    await send(page).click();
  }
  await expect(held(page).locator('summary')).toHaveCount(2);
  await attach(page, LATER);
  await composer(page).fill(DRAFT);
  const stopped = page.waitForResponse(response => new URL(response.url()).pathname === '/chat/interrupt');
  await page.getByRole('button', { name: 'Stop this reply' }).click();
  expect((await (await stopped).json()).interrupted).toBe(1);
  await expect(transcript(page)).toContainText('You stopped this turn');
  await expect(page.getByText('Unsent text saved', { exact: true })).toBeVisible();
  const words = await history();
  expect(words.filter(turn => turn.role === 'user').map(turn => turn.content.split('\n')[0])).toEqual([QUESTION, SLOW]);
  const before = await seen();
  expect(before.questions[0]).toContain(QUESTION);
  expect(before.questions[0]).toContain(FILE.text.trim());
  expect(before.questions.filter(text => text.includes(SLOW))).toHaveLength(1);

  // The hub ends in the middle of all this, without a chance to finish, and is started again.
  await place.ask('kill');
  await expect(context.request.get(`http://127.0.0.1:${PORT}/readyz`)).rejects.toThrow();
  await place.ask('start');
  expect(await history()).toEqual(words);
  expect((await read(`/api/workshop/boards/${board}`)).board).toEqual(saved);
  const workshop = await context.newPage();
  await workshop.goto('/v2/workshop');
  const again = await exported(workshop);
  expect(createHash('sha256').update(again).digest('hex')).toBe(createHash('sha256').update(file).digest('hex'));
  await workshop.close();

  // The open tab still has everything that was not sent, the file too.
  await expect(held(page).locator('summary')).toHaveCount(2);
  await expect(composer(page)).toHaveValue(DRAFT);
  await expect(page.locator('.office-attached')).toContainText(LATER.name);
  await expect(page.locator('.office-attached')).toContainText('water: 90');
  expect((await seen()).questions).toEqual(before.questions);

  // One waiting question is released: one request, and the other one still waits.
  const oneMore = async (text: string, since: Seen) => {
    await expect.poll(async () => (await seen()).questions.length).toBe(since.questions.length + 1);
    await expect(replies(page).last()).toContainText(`A short answer to: ${text}`);
    const now = await seen();
    expect(now.questions.slice(since.questions.length)).toEqual([text]);
    expect(now.others).toBe(since.others);
    return now;
  };
  await held(page).locator('summary').first().click();
  await expect(held(page)).toContainText(FIRST);
  await held(page).getByRole('button', { name: 'Send this follow-up' }).click();
  const released = await oneMore(FIRST, before);
  await expect(held(page).locator('summary')).toHaveCount(1);
  await expect(composer(page)).toHaveValue(DRAFT);
  await expect(page.getByText('Unsent text saved', { exact: true })).toBeVisible();

  // The tab is closed and the chat opened again: the saved words are there, the rest is in the copy.
  await page.close();
  page = await context.newPage();
  await page.goto('/v2/chat', { waitUntil: 'domcontentloaded' });
  await expect(asked(page)).toHaveText([QUESTION, SLOW, FIRST]);
  await expect(transcript(page)).toContainText('Total: 1650');
  await expect(transcript(page).locator('[data-saved-fragment]')).toContainText('word3 ');
  await expect(composer(page)).toHaveValue('');
  await option(page, 'Recover unsent text');
  const recovery = page.getByRole('dialog', { name: 'Recover unsent text' });
  await recovery.getByLabel('Local passphrase').fill(PASSPHRASE);
  await recovery.getByRole('button', { name: 'Unlock' }).click();
  await expect(recovery.getByRole('textbox', { name: 'Saved draft' })).toHaveValue(DRAFT);
  const waiting = recovery.getByRole('textbox', { name: 'Held follow-up 1' });
  await expect(waiting).toHaveValue(SECOND);
  await expect(recovery).toContainText('These attachments of the draft are lost.');
  await expect(recovery.getByRole('listitem')).toHaveText([LATER.name]);
  const text = await waiting.inputValue();
  await recovery.getByRole('button', { name: 'Close' }).click();
  expect((await seen()).questions).toEqual(released.questions);   // opening it again asked nothing
  await composer(page).fill(text);
  await send(page).click();
  const caught = await oneMore(SECOND, released);

  // The program that serves the model ends. The chat says so and offers what to do; nothing else is asked.
  const calls = caught.outgoing.length;
  await place.ask('model off');
  await composer(page).fill(LAST);
  await send(page).click();
  const choice = transcript(page).getByRole('group', { name: 'This question has no answer yet.' });
  await expect(choice).toBeVisible();
  await expect(replies(page).last()).toContainText("I can't reach the local LM Studio model right now.");
  await expect(choice.getByRole('link', { name: 'Open Model setup in a new tab' })).toHaveAttribute('href', '/v2/console/model-setup');
  const alone = await seen();
  expect(alone.questions).toEqual(caught.questions);
  expect(alone.outgoing.slice(calls)).toEqual([]);
  expect(new Set(alone.outgoing.map(row => row.host))).toEqual(new Set([TOKENIZER_WORDS]));
  expect([...contacted]).toEqual([`127.0.0.1:${PORT}`]);

  // With the model back, the choice asks the same question once.
  await place.ask('model on');
  await choice.getByRole('button', { name: 'Ask again' }).click();
  const answered = await oneMore(LAST, caught);
  await expect(choice).toHaveCount(0);
  await expect(held(page)).toHaveCount(0);
  await expect(asked(page)).toHaveText([QUESTION, SLOW, FIRST, SECOND, LAST, LAST]);
  expect(answered.outgoing.slice(calls)).toEqual([]);
  expect((await read(`/api/workshop/boards/${board}`)).board).toEqual(saved);
});
