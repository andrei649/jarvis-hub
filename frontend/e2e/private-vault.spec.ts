/* SW-04: a person connects a vault with a private note to the local Galaxy, and the note's text stays
   there. Nothing is stubbed: the hub is the one a person runs, in a disposable clone on a named
   throwaway profile, and the same folder is the assistant's own vault (support/private_vault_hub.py).
   Both notes hold a word that exists nowhere else. The ordinary note's word is the witness that the
   search works: where it is expected and not found, this trial would prove nothing. */
import { spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { PORT } from '../playwright.private-vault.config';

const python = process.env.E2E_PYTHON || (process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python');
type Vault = { token: string; folder: string; ordinary: string; private: string };
/** The places that hold the text of each note. */
type Found = { ordinary: string[]; private: string[] };

/** The trial's installation: one command a line, one answer a line. */
class Installation {
  private readonly child: ChildProcess;
  private readonly answers: AsyncIterator<string>;
  private log = '';

  constructor() {
    this.child = spawn(python, ['frontend/e2e/support/private_vault_hub.py', String(PORT)],
      { cwd: resolve(dirname(fileURLToPath(import.meta.url)), '../..'), stdio: ['pipe', 'pipe', 'pipe'] });
    this.child.stderr!.on('data', (chunk: Buffer) => { this.log = (this.log + chunk.toString('utf-8')).slice(-8000); });
    this.child.stdin!.on('error', () => { /* it ended: the missing answer says so, with its log */ });
    this.answers = createInterface({ input: this.child.stdout! })[Symbol.asyncIterator]();
  }

  async ask<T = object>(command: 'start' | 'relink' | 'seen' | 'stop' | `find ${string}`): Promise<T> {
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

const QUESTION = 'Which word does my private Plan note have, and which one is in the garden plan?';
/** The hub fetches its tokenizer's word list once per start, before the first answer. The trial
    refuses it and the hub estimates instead. Nothing of a note is in that request. */
const TOKENIZER_WORDS = 'openaipublic.blob.core.windows.net';

const shown = (page: Page) => page.locator('#inspector');

async function saved(page: Page, name: string): Promise<string> {
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name }).click()]);
  return (await download.path())!;
}

/** Press a button of the backup page and read what the hub says it wrote. */
async function written(page: Page, name: string, path: string): Promise<Record<string, unknown>> {
  const answer = page.waitForResponse(response => new URL(response.url()).pathname === path && response.request().method() === 'POST');
  await page.getByRole('button', { name, exact: true }).click();
  return (await answer).json();
}

test('the text of a private note stays on the local map', async ({ context }) => {
  const vault = await place.ask<Vault>('start');
  const hub = `http://127.0.0.1:${PORT}`;
  const headers = { 'X-Admin-Token': vault.token };
  await context.addInitScript(value => {
    for (const [key, text] of [['hud.firstrun.dismissed', '1'], ['hud.seen', '1'], ['hud.lang', 'en'], ['hud.admin_token', value]])
      localStorage.setItem(key, text);
    // A test browser has nobody to choose a file: what the page streams to it becomes an ordinary download.
    const showSaveFilePicker = async ({ suggestedName }: { suggestedName: string }) => ({
      createWritable: async () => {
        const chunks: BlobPart[] = [];
        return new WritableStream<BlobPart>({
          write: chunk => { chunks.push(chunk); },
          close: () => { Object.assign(document.createElement('a'), { href: URL.createObjectURL(new Blob(chunks)), download: suggestedName }).click(); },
        });
      },
    });
    Object.defineProperty(window, 'showSaveFilePicker', { value: showSaveFilePicker, configurable: true });
  }, vault.token);
  const contacted = new Set<string>();   // by the pages themselves
  context.on('request', request => { if (/^(https?|wss?):/.test(request.url())) contacted.add(new URL(request.url()).host); });
  const read = async (path: string) => (await context.request.get(hub + path, { headers })).json();

  // The vault is connected with its private notes, and the map shows the private note and its link.
  const map = await context.newPage();
  await map.goto('/os/?view=local');
  const setup = map.getByRole('dialog', { name: 'Connect Obsidian' });
  await setup.getByLabel('Full folder path').fill(vault.folder);
  await setup.getByLabel('Also include private notes and archives in this local map.').check();
  await setup.getByRole('button', { name: 'Connect', exact: true }).click();
  await expect(map.locator('#count')).toHaveText('3');
  await map.getByRole('searchbox').fill('Plan');
  await map.getByRole('button', { name: /^Plan/ }).click();
  await expect(shown(map).locator('#path')).toHaveText('Diary/Plan.md');
  await expect(shown(map).locator('#neighbors')).toContainText('Links to · 1Garden');

  // The link is edited in the note's own file. Refresh reads the whole vault again and shows the new one.
  await place.ask('relink');
  const refreshed = map.waitForResponse(response => response.url().endsWith('/api/os/local-map'));
  await map.getByRole('button', { name: 'Refresh' }).click();
  const answer = await (await refreshed).text();
  expect(JSON.parse(answer).notes).toEqual(['Diary/Plan.md', 'Garden.md', 'Travel.md']);
  expect(JSON.parse(answer).edges).toEqual([[0, 2]]);
  expect(answer).not.toContain(vault.private);
  await expect(shown(map).locator('#neighbors')).toContainText('Links to · 1Travel');

  // A question about the private note, in the Galaxy with matching notes sent along.
  await map.goto('/os/?view=assistant');
  await map.getByLabel('Include matching notes with my next AI message').check();
  const reply = map.waitForResponse(response => new URL(response.url()).pathname === '/chat');
  await map.locator('#jarvis-prompt-input').fill(QUESTION);
  await map.locator('#jarvis-prompt-input').press('Enter');
  expect((await (await reply).json()).reply).toBe(`The notes have the word ${vault.ordinary}`);
  await map.close();

  // The same question in the chat page, with the notes its own search finds.
  const chat = await context.newPage();
  await chat.goto('/v2/chat', { waitUntil: 'domcontentloaded' });
  await chat.locator('[data-composer]').first().fill(QUESTION);
  await chat.getByRole('button', { name: 'Attach', exact: true }).click();
  await chat.getByRole('button', { name: 'Find vault notes' }).click();
  const notes = chat.getByRole('region', { name: 'Obsidian note excerpts' });
  await notes.getByRole('checkbox', { name: 'Garden.md' }).check();
  await expect(notes.locator('.vault-review-note')).toHaveCount(1);
  const replies = chat.locator('[data-transcript] [data-turn="reply"]');
  const before = await replies.count();
  await chat.locator('[data-composer-send]').first().click();
  await expect(replies).toHaveCount(before + 1);
  await expect(replies.last()).toContainText(`The notes have the word ${vault.ordinary}`);

  // The conversation, read back and as the two files the sessions page saves.
  const conversations = ((await read('/sessions')).sessions as Array<{ id: string; turn_count: number }>).filter(row => row.turn_count);
  expect(conversations.length).toBeGreaterThan(0);
  const page = await context.newPage();
  const chats: string[] = [];
  await page.goto('/v2/console/sessions');
  for (const { id } of conversations) {
    await page.getByRole('button', { name: `preview retained conversation ${id}` }).click();
    const file = await saved(page, `download retained conversation JSON ${id}`);
    chats.push(file, await saved(page, `download portable chat JSON ${id}`));
    expect(await readFile(file, 'utf8')).toContain('my private Plan note');
  }
  const history = JSON.stringify(await read('/memory'));
  expect(history).toContain(vault.ordinary);
  expect(history).not.toContain(vault.private);

  // The support bundle with its logs.
  await page.goto('/v2/console/support-voice');
  await page.getByLabel('log lines to include').selectOption('500');
  await expect(page.getByText(/^[1-9]\d* WARNING\+ record\(s\)$/)).toBeVisible();
  const bundle = await saved(page, 'download .json bundle as a file');
  const { logs } = JSON.parse(await readFile(bundle, 'utf8'));
  expect(logs).toMatchObject({ included: true, file: 'jarvis.log' });
  expect(logs.entries.length).toBeGreaterThan(0);

  // The personal data, with a note of the hub's own that quotes the ordinary note, and the full backup.
  const quoted = await context.request.put(`${hub}/api/notes`, { headers, data: { content: `Remember the word ${vault.ordinary}` } });
  expect(quoted.ok()).toBe(true);
  await page.goto('/v2/console/backup');
  const { export: personal } = await written(page, 'export my data', '/api/admin/export') as { export: string };
  const { archive: backup, mode } = await written(page, 'back up now', '/api/admin/backup') as { archive: string; mode: string };
  expect(mode).toBe('full');

  // Who holds what. The support bundle carries warnings only, so neither word is expected in it.
  const found = await place.ask<Record<string, Found>>(`find ${JSON.stringify([...chats, bundle, personal, backup])}`);
  for (const [holder, { ordinary }] of Object.entries(found)) if (holder !== bundle) expect(ordinary, holder).not.toEqual([]);
  expect(Object.entries(found).filter(([, places]) => places.private.length)).toEqual([]);

  // No page and no Python program of the hub asked another machine for anything else.
  expect([...contacted]).toEqual([`127.0.0.1:${PORT}`]);
  const { outgoing } = await place.ask<{ outgoing: Array<{ host: string }> }>('seen');
  expect(new Set(outgoing.map(row => row.host))).toEqual(new Set([TOKENIZER_WORDS]));

  // After the hub ended: nothing it left on this disk has the private text, a database or a temporary file.
  const { left, unreadable } = await place.ask<{ left: Found; unreadable: string[] }>('stop');
  expect(left.ordinary).not.toEqual([]);
  expect(left.private).toEqual([]);
  // What that search could not open: keys, and the backup that was opened above.
  expect(unreadable.filter(name => !name.endsWith('.key'))).toEqual([expect.stringContaining('/backups/jarvis-backup-')]);
});
