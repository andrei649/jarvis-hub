/* H139, H522 — the composer in a real browser over the real hub: a pasted and a dropped picture, one
   that is too large, the same picture after the hub starts anew, a picture and a file the message
   carries, and a learning request from a link. The models are a loopback server that writes down
   what it was asked. */
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { PORT } from '../playwright.composer-live.config';
import { MemoryGraphHub } from './support/memory-graph-hub';

const hub = new MemoryGraphHub(PORT, 'composer_hub.py');
const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC';
const HEADERS = { 'X-User-Token': 'composer-user', 'X-Admin-Token': 'composer-owner', 'Content-Type': 'application/json' };
const setMode = async (mode: string) => {
  const answer = await fetch(`http://127.0.0.1:${PORT}/api/admin/settings/llm`, { method: 'PUT', headers: HEADERS, body: JSON.stringify({ values: { image_input_mode: mode } }) });
  expect(answer.status, await answer.text()).toBe(200);
};
type Asked = { model: string; messages: { role: string; content: unknown }[] };
const asked = (): Asked[] => {
  const log = join(hub.home, 'asked.jsonl');
  return existsSync(log) ? readFileSync(log, 'utf-8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line)) : [];
};
const pictures = (request: Asked) => JSON.stringify(request).split('data:image/png;base64,').length - 1;

const composer = (page: Page) => page.locator('[data-composer]');
const send = (page: Page) => page.locator('[data-composer-send]');
const give = (page: Page, how: 'paste' | 'drop', name: string, type: string, base64: string, padding = 0) =>
  composer(page).evaluate((element, { how, name, type, base64, padding }) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([Uint8Array.from(atob(base64), letter => letter.charCodeAt(0)), new Uint8Array(padding)], name, { type }));
    element.dispatchEvent(how === 'paste' ? new ClipboardEvent('paste', { clipboardData: transfer, bubbles: true, cancelable: true })
      : new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true }));
  }, { how, name, type, base64, padding });
const open = async (page: Page, address = '/v2/chat') => {
  await page.goto(address);
  await expect(composer(page)).toBeEditable();
  await expect(page.getByRole('group', { name: /^Write to / })).toBeVisible();
};

test.describe.configure({ mode: 'serial' });
test.beforeAll(async () => { test.setTimeout(150_000); await hub.start(); });
test.afterAll(async () => { await hub.discard(); });
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
});

test('a pasted and a dropped picture reach the agent’s model, a too large one is refused, and both are there after a restart', async ({ page }) => {
  test.setTimeout(240_000);
  await setMode('native');
  await open(page);
  await give(page, 'paste', 'pasted.png', 'image/png', PNG);
  await give(page, 'drop', 'dropped.png', 'image/png', PNG, 1);
  await expect(page.getByAltText('pasted.png')).toBeVisible();
  await expect(page.getByAltText('dropped.png')).toBeVisible();
  await give(page, 'drop', 'huge.png', 'image/png', PNG, 4 * 1024 * 1024);
  await expect(page.getByText('huge.png: image must be between 1 byte and 4 MiB')).toBeVisible();
  await expect(page.getByAltText('huge.png')).toHaveCount(0);
  await expect(page.locator('[data-input-mode="native"]')).toHaveText('The agent’s own model gets the images.');
  await composer(page).fill('What does the sign say?');
  await expect(send(page)).toBeEnabled();
  expect(asked().filter(pictures)).toEqual([]);
  await send(page).click();
  await expect(page.getByText('It says gate seven.', { exact: true })).toBeVisible();
  expect(asked().filter(pictures).map(request => [request.model, pictures(request)])).toEqual([['agent-model', 2]]);

  await hub.restart();
  await open(page);
  await page.getByRole('button', { name: 'Attach', exact: true }).click();
  await page.getByRole('button', { name: 'Use previous image' }).first().click();
  await page.getByRole('checkbox', { name: /What does the sign say\?/ }).check();
  await composer(page).fill('And its colour?');
  await expect(send(page)).toBeEnabled();
  await send(page).click();
  await expect(page.getByText('It says gate seven.', { exact: true })).toHaveCount(2);
  expect(asked().filter(pictures).map(request => [request.model, pictures(request)])).toEqual([['agent-model', 2], ['agent-model', 2]]);
});

test('a picture the message names is opened after a click, and the agent answers from its description', async ({ page }) => {
  await setMode('described');
  const picture = join(hub.home, 'pictures', 'gate sign.png');
  writeFileSync(picture, Buffer.from(PNG, 'base64'));
  const before = asked().length;
  await open(page);
  const opened: string[] = [];
  page.on('request', request => { if (request.url().includes('named-image')) opened.push(request.url()); });
  await composer(page).fill(`Which gate is on "${picture}"?`);
  const attach = page.getByRole('button', { name: `Attach ${picture}` });
  await expect(attach).toBeVisible();
  expect(opened).toEqual([]);
  await attach.click();
  await expect(page.getByAltText('gate sign.png')).toBeVisible();
  await expect(page.locator('[data-input-mode="described"]')).toContainText('answers from it without seeing the images');
  await expect(send(page)).toBeEnabled();
  await send(page).click();
  await expect(page.locator('[data-turn="vision"]').filter({ hasText: 'A red sign that says GATE 7.' })).toBeVisible();
  await expect(page.getByText('It says gate seven.', { exact: true }).last()).toBeVisible();
  await expect.poll(() => asked().slice(before).some(request => request.model === 'agent-model' && JSON.stringify(request).includes('A red sign that says GATE 7.'))).toBe(true);
  expect(asked().slice(before).filter(pictures).map(request => request.model)).toEqual(['describer']);
});

test('a dropped file goes to the agent as text, is there after a restart, and is gone after Delete', async ({ page }) => {
  test.setTimeout(240_000);
  await open(page);
  await give(page, 'drop', 'invoice.txt', 'text/plain', Buffer.from('Invoice 41 is 812 lei.').toString('base64'));
  await expect(page.getByText('invoice.txt', { exact: true })).toBeVisible();
  await composer(page).fill('What is the total?');
  const before = asked().length;
  await send(page).click();
  await expect.poll(() => asked().slice(before).some(request => JSON.stringify(request).includes('Invoice 41 is 812 lei.'))).toBe(true);
  await expect(page.locator('[data-chat-file]')).toHaveCount(0);

  await hub.restart();
  await open(page);
  await page.getByRole('button', { name: 'Attach', exact: true }).click();
  await page.getByRole('button', { name: 'Files kept in this chat' }).click();
  await expect(page.locator('[data-chat-file="kept"]')).toHaveCount(1);
  await page.getByRole('button', { name: 'Delete: invoice.txt' }).click();
  await expect(page.getByText('No files are kept for this chat and agent.')).toBeVisible();
  await page.reload();
  await expect(composer(page)).toBeEditable();
  await page.getByRole('button', { name: 'Attach', exact: true }).click();
  await page.getByRole('button', { name: 'Files kept in this chat' }).click();
  await expect(page.getByText('No files are kept for this chat and agent.')).toBeVisible();
});

test('a learning link fills the composer and sends nothing until Send', async ({ page }) => {
  const sent: string[] = [];
  page.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/chat/stream')) sent.push(JSON.parse(request.postData()!).message); });
  await open(page, '/v2/chat?learn=how%20we%20file%20invoices');
  await expect(composer(page)).toHaveValue('/learn how we file invoices');
  await expect(page.getByText(/came from a link\. Read it before you send it; nothing was sent/)).toBeVisible();
  expect(new URL(page.url()).search).toBe('');
  await page.reload();
  await expect(composer(page)).toHaveValue('');
  await open(page, '/v2/chat?learn=how%20we%20file%20invoices');
  await expect(composer(page)).toHaveValue('/learn how we file invoices');
  expect(sent).toEqual([]);
  await send(page).click();
  await expect.poll(() => sent).toEqual(['/learn how we file invoices']);
});
