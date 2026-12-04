/* Opt-in integrated local evidence. Run with WORKSHOP_LOCAL_ACCEPTANCE=1 E2E_PORT=18091. */
import { createHash, randomUUID } from 'node:crypto';
import { mkdtemp, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { join, resolve } from 'node:path';
import { execFileSync, spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { createServer as createHttpServer } from 'node:http';
import { expect, test } from '@playwright/test';

test.skip(process.env.WORKSHOP_LOCAL_ACCEPTANCE !== '1', 'Explicit local synthetic acceptance only');
test.use({ channel: 'chrome' });

async function freePort(): Promise<number> {
  const server = createServer();
  await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok));
  const port = (server.address() as { port: number }).port;
  await new Promise<void>(ok => server.close(() => ok()));
  return port;
}

test('a downloaded calculator works offline with unsaved inputs and leaves its card unchanged', async ({ page, request, browser }, info) => {
  const title = `Calculator ${randomUUID().slice(0, 8)}`;
  const { board } = await (await request.post('/api/workshop/boards', { data: { title } })).json();
  const url = `/api/workshop/boards/${board.id}`;
  const content = JSON.stringify({
    nerva_preview: 1, title, text: 'Board only',
    calculator: {
      fields: [{ id: 'income', label: 'Income', initial: 20 }, { id: 'rent', label: 'Rent', initial: 10 }],
      results: [{ id: 'balance', label: 'Balance', op: 'subtract', inputs: ['income', 'rent'] }],
      chart: ['balance'],
    },
  });
  expect((await request.post(`${url}/cards`, { data: { title, kind: 'code', content } })).status()).toBe(201);
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto('/v2/workshop');
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  await page.getByRole('textbox', { name: 'Rent' }).fill('25');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download offline calculator' }).click();
  const file = info.outputPath('calculator.html');
  await (await download).saveAs(file);
  expect(await readFile(file, 'utf8')).not.toContain('Board only');
  const { cards } = (await (await request.get(url)).json()).board;
  expect(cards[0].versions.map((v: { content: string }) => v.content)).toEqual([content]);

  const offline = await browser.newContext({ offline: true, viewport: { width: 320, height: 800 } });
  try {
    const copy = await offline.newPage();
    const external: string[] = [];
    copy.on('request', req => { if (!req.url().startsWith('file:')) external.push(req.url()); });
    await copy.goto(pathToFileURL(file).href);
    const result = copy.locator('output');
    await expect(result).toHaveText('-5');
    await expect(copy.locator('i.negative')).toHaveCount(1);
    await copy.getByLabel('Rent').fill('12');
    await expect(result).toHaveText('8');
    await copy.getByRole('button', { name: 'Reset inputs' }).click();
    await expect(result).toHaveText('-5');
    expect(await copy.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(external).toEqual([]);
  } finally {
    await offline.close();
  }
});

test('WP18 edits one of two identically labelled controls and restores the working version', async ({ page, request }) => {
  const title = `Two counters ${randomUUID().slice(0, 8)}`;
  const created = await request.post(`/api/workshop/boards`, { data: { title } });
  expect(created.status()).toBe(201);
  const { board } = await created.json();
  const url = `/api/workshop/boards/${board.id}`;
  const original = {
    nerva_preview: 1, title: 'Regional counts',
    counters: [{ id: 'north', label: 'North', initial: 63 }, { id: 'south', label: 'South', initial: 44 }],
    buttons: ['north', 'south'].map(target => ({ label: 'Add', action: { kind: 'increment', target, amount: 1 } })),
  };
  const file = await request.post(`${url}/cards`, { data: { kind: 'code', title: 'Controls', content: JSON.stringify(original) } });
  expect(file.status()).toBe(201);
  const { card } = await file.json();
  const control = await request.post(`${url}/cards`, { data: { kind: 'markdown', title: 'Control note', content: 'Keep this note.' } });
  expect(control.status()).toBe(201);
  const snapshot = async () => (await (await request.get(url)).json()).board.cards;
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/v2/workshop`);
  if (await page.getByRole('button', { name: /continue to cockpit/i }).isVisible()) {
    await page.getByRole('button', { name: /continue to cockpit/i }).click();
  }
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  const artifact = page.locator(`[data-card-id="${card.id}"]`);
  const button = (name: string) => artifact.getByRole('button', { name, exact: true });
  await button('Open preview').click();
  await button('Rename a button').press('Enter');
  await button('Add · south').press('Enter');
  const label = artifact.getByRole('textbox', { name: 'Button label' });
  await expect(label).toBeFocused();
  await label.fill('Add South');
  await expect(artifact.getByText('South: 44', { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await button('Save label').press('Enter');
  await expect.poll(async () => (await snapshot())[0].versions.length).toBe(2);
  const [changed, untouched] = await snapshot();
  const expected = structuredClone(original);
  expected.buttons[1].label = 'Add South';
  expect(JSON.parse(changed.versions[1].content)).toEqual(expected);
  expect(untouched.versions).toHaveLength(1);
  expect(untouched.versions[0].content).toBe('Keep this note.');
  await page.reload();
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  await button('Open preview').click();
  await button('Add South').click();
  await expect(artifact.getByText('South: 45', { exact: true })).toBeVisible();
  await expect(artifact.getByText('North: 63', { exact: true })).toBeVisible();
  await button('Add').click();
  await expect(artifact.getByText('North: 64', { exact: true })).toBeVisible();
  await artifact.getByRole('button', { name: /history & review/i }).click();
  await button('Restore v1 as latest').click();
  await expect.poll(async () => (await snapshot())[0].versions.length).toBe(3);
  const [restored] = await snapshot();
  expect(restored.versions[2].content).toBe(restored.versions[0].content);
  await button('Open preview').click();
  await expect(button('Add')).toHaveCount(2);
});

test('WP17 immutable native download imports into a separate empty authenticated profile', async ({ browser, page, request }) => {
  test.setTimeout(180_000);
  const title = `WP17 synthetic ${randomUUID().slice(0, 8)}`;
  const sourceText = 'Portable source alpha\nPortable source beta';
  const created = await request.post(`/api/workshop/boards`, { data: { title,
    context_refs: [{ kind: 'file', ref: 'C:/synthetic/private.txt', label: 'Synthetic notes', excerpt: sourceText }] } });
  expect(created.status()).toBe(201);
  const board = (await created.json()).board;
  const cardResponse = await request.post(`/api/workshop/boards/${board.id}/cards`,
    { data: { title: 'Portable artifact', kind: 'markdown', content: 'first version' } });
  expect(cardResponse.status()).toBe(201);
  const card = (await cardResponse.json()).card;
  expect((await request.put(`/api/workshop/boards/${board.id}/cards/${card.id}`,
    { data: { content: 'second version' } })).ok()).toBe(true);
  const taskBase = `/api/workshop/boards/${board.id}/tasks`;
  const launched = await request.post(taskBase, { data: { card_id: card.id,
    instruction: 'Write one clear sentence about synthetic notes and version history.' } });
  expect(launched.status()).toBe(201);
  const taskId = (await launched.json()).task.id;
  let generated: any;
  for (let attempt = 0; attempt < 100; attempt++) {
    generated = (await (await request.get(`${taskBase}/${taskId}`)).json()).task;
    if (['done', 'failed'].includes(generated.status)) break;
    await new Promise(ok => setTimeout(ok, 1000));
  }
  expect(generated.status).toBe('done');
  expect(generated.result.source_receipt.models.length).toBeGreaterThan(0);
  expect((await request.post(`${taskBase}/${taskId}/approve`)).status()).toBe(200);
  const before = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
  expect(before.cards[0].versions[2].source_receipt.task_id).toBe(taskId);
  await page.addInitScript(() => {
    localStorage.setItem('hud.firstrun.dismissed', '1');
    Object.defineProperty(window, 'showSaveFilePicker', { value: undefined, configurable: true });
  });
  await page.goto(`/v2/workshop`);
  await expect(page.locator('[data-page="workshop"]')).toBeVisible();
  if (await page.getByRole('button', { name: /continue to cockpit/i }).isVisible())
    await page.getByRole('button', { name: /continue to cockpit/i }).click();
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  await page.getByText('Import or export a board', { exact: true }).click();
  await expect(page.getByText(/Office originals and edited binaries saved in this browser/)).toBeVisible();
  await page.getByRole('button', { name: 'Preview copy' }).click();
  await expect(page.locator('.n-ws-handoff__details').first()).toContainText('Portable artifact');
  const uiDigest = (await page.locator('.n-ws-handoff__details code').first().textContent())!.trim();
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: 'Choose destination and save' }).click(),
  ]);
  expect(download.suggestedFilename()).toBe(`workshop-${uiDigest.slice(0, 12)}.json`);
  const bytes = await readFile((await download.path())!);
  const envelope = JSON.parse(bytes.toString('utf8'));
  expect(envelope.sha256).toBe(uiDigest);
  expect(envelope.payload.source_manifest).toEqual([{ source_id: before.context_refs[0].source_id,
    sha256: createHash('sha256').update(sourceText).digest('hex') }]);
  expect(bytes.toString('utf8')).not.toContain('C:/synthetic/private.txt');
  expect(bytes.toString('utf8')).not.toContain('"models"');
  expect(bytes.toString('utf8')).not.toContain('"task_id"');
  const after = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
  expect(after.cards[0].versions).toEqual(before.cards[0].versions);

  const port = await freePort();
  const dest = `http://127.0.0.1:${port}`;
  const dataRoot = await mkdtemp(join(tmpdir(), 'nerva-wp17-profile-'));
  const token = `wp17-${randomUUID()}`;
  const repo = resolve(process.cwd(), '..');
  const python = process.env.E2E_PYTHON || join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  const hub = spawn(python, ['serve.py'], { cwd: repo, windowsHide: true,
    env: { ...process.env, JARVIS_TESTING: '1', JARVIS_HOME: dataRoot, JARVIS_PORT: String(port),
      JARVIS_ADMIN_TOKEN: token, JARVIS_USER_TOKEN: token, JARVIS_LOG_LEVEL: 'warning',
      JARVIS_AUX_ONESHOT_MODEL: 'qwen3.6:27b' },
    stdio: 'ignore' });
  try {
    let ready = false;
    for (let attempt = 0; attempt < 120; attempt++) {
      try { ready = (await request.get(`${dest}/status`, { timeout: 1000 })).ok(); } catch { /* starting */ }
      if (ready) break;
      await new Promise(ok => setTimeout(ok, 500));
    }
    expect(ready, 'separate fixture hub started').toBe(true);
    expect((await request.get(`${dest}/api/workshop/boards`)).status()).toBe(401);
    const auth = { 'X-Admin-Token': token };
    const empty = await request.get(`${dest}/api/workshop/boards`, { headers: auth });
    expect((await empty.json()).boards).toEqual([]);
    expect((await request.post(`${dest}/api/workshop/handoff/inspect`, { data: envelope })).status()).toBe(401);
    expect((await request.post(`${dest}/api/workshop/handoff/inspect`, {
      headers: { 'X-User-Token': token }, data: envelope })).status()).toBe(401);
    const other = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
    try {
      await other.addInitScript(value => {
        localStorage.setItem('hud.admin_token', value);
        localStorage.setItem('hud.user_token', value);
        localStorage.setItem('hud.firstrun.dismissed', '1');
      }, token);
      const importedPage = await other.newPage();
      await importedPage.goto(`${dest}/v2/workshop`);
      if (await importedPage.getByRole('button', { name: /continue to cockpit/i }).isVisible())
        await importedPage.getByRole('button', { name: /continue to cockpit/i }).click();
      await expect(importedPage.getByText('No boards yet. Create your first board.')).toBeVisible();
      await importedPage.getByText('Import or export a board', { exact: true }).click();
      await importedPage.getByLabel('Choose a portable file').setInputFiles({
        name: download.suggestedFilename(), mimeType: 'application/json', buffer: bytes });
      await importedPage.getByRole('button', { name: 'Inspect file' }).click();
      await expect(importedPage.locator('.n-ws-handoff__details')).toContainText(uiDigest);
      await importedPage.getByRole('button', { name: 'Import as a new board' }).click();
      await expect(importedPage.getByLabel('Board', { exact: true })).toBeVisible();
      const rows = (await (await request.get(`${dest}/api/workshop/boards`, { headers: auth })).json()).boards;
      expect(rows).toHaveLength(1);
      expect(rows[0].id).not.toBe(board.id);
      const imported = (await (await request.get(`${dest}/api/workshop/boards/${rows[0].id}`, { headers: auth })).json()).board;
      expect(imported.cards[0].versions.map((v: any) => v.content)).toEqual(['first version', 'second version', generated.result.content]);
      expect(imported.cards[0].versions.every((v: any) => v.author === 'imported:unverified')).toBe(true);
      expect(imported.cards[0].versions[2].source_receipt.imported_unverified).toBe(true);
      expect(imported.cards[0].versions[2].source_receipt.task_id).toBeUndefined();
      expect(imported.cards[0].versions[2].source_receipt.models).toBeUndefined();
      expect(imported.context_refs[0].source_id).not.toBe(before.context_refs[0].source_id);
      expect(imported.portable_sha256).toBe(uiDigest);
      expect(await importedPage.getByLabel('Board', { exact: true }).inputValue()).toBe(rows[0].id);
    } finally { await other.close(); }
  } finally { hub.kill(); }
});

test('WP10 two local tasks retain a pending draft across page reload and apply only after approval', async ({ page, request }) => {
  test.setTimeout(180_000);
  const title = `WP10 synthetic ${randomUUID().slice(0, 8)}`;
  const created = await request.post(`/api/workshop/boards`, { data: { title,
    context_refs: [{ kind: 'file', ref: 'synthetic.txt', label: 'Task source', excerpt: 'A small synthetic source.' }] } });
  expect(created.status()).toBe(201);
  const board = (await created.json()).board;
  const firstResponse = await request.post(`/api/workshop/boards/${board.id}/cards`,
    { data: { title: 'First task card', kind: 'markdown', content: 'Initial first card.' } });
  const secondResponse = await request.post(`/api/workshop/boards/${board.id}/cards`,
    { data: { title: 'Second task card', kind: 'markdown', content: 'Initial second card.' } });
  const firstCard = (await firstResponse.json()).card;
  const secondCard = (await secondResponse.json()).card;
  await page.addInitScript(() => localStorage.setItem('hud.firstrun.dismissed', '1'));
  await page.goto(`/v2/workshop`);
  await expect(page.locator('[data-page="workshop"]')).toBeVisible();
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  await page.locator('summary').getByText('Board tasks', { exact: true }).click();
  const tasks = page.locator('.n-ws-tasks');
  await tasks.getByLabel('Target card').selectOption(firstCard.id);
  await tasks.getByLabel('Task instruction').fill('Rewrite this as one clear sentence about a synthetic project plan.');
  const firstPending = page.waitForResponse(response => response.url().endsWith(`/api/workshop/boards/${board.id}/tasks`)
    && response.request().method() === 'POST');
  await tasks.getByRole('button', { name: 'Launch local task' }).click();
  const firstTask = (await (await firstPending).json()).task;
  expect(firstTask.status).toBe('active');
  await tasks.getByLabel('Target card').selectOption(secondCard.id);
  await tasks.getByLabel('Task instruction').fill('Summarize this synthetic second card.');
  const secondPending = page.waitForResponse(response => response.url().endsWith(`/api/workshop/boards/${board.id}/tasks`)
    && response.request().method() === 'POST');
  await tasks.getByRole('button', { name: 'Launch local task' }).click();
  const secondTask = (await (await secondPending).json()).task;
  expect(secondTask.id).not.toBe(firstTask.id);
  await tasks.locator('.n-ws-tasks__list > li').filter({ hasText: `#${secondTask.id} ·` })
    .getByRole('button', { name: 'Cancel task' }).click();
  await expect(tasks.getByText(`#${secondTask.id} · Second task card · cancelled`)).toBeVisible();
  const unapproved = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
  expect(unapproved.cards.find((card: any) => card.id === firstCard.id).versions).toHaveLength(1);
  await page.reload();
  await page.getByLabel('Board', { exact: true }).selectOption(board.id);
  await page.locator('summary').getByText('Board tasks', { exact: true }).click();
  await expect(page.locator('.n-ws-tasks').getByText(`#${secondTask.id} · Second task card · cancelled`)).toBeVisible();
  await expect(page.locator('.n-ws-tasks').getByText(`#${firstTask.id} · First task card · done`)).toBeVisible({ timeout: 100_000 });
  const ready = await request.get(`/api/workshop/boards/${board.id}/tasks/${firstTask.id}`);
  const draft = (await ready.json()).task;
  expect(draft.result.content).not.toBe('Initial first card.');
  expect(draft.context.source_receipt.sources[0].quote).toBe('A small synthetic source.');
  expect(draft.result.source_receipt.models.length).toBeGreaterThan(0);
  const stillUnapproved = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
  expect(stillUnapproved.cards.find((card: any) => card.id === firstCard.id).versions).toHaveLength(1);
  await tasks.locator('.n-ws-tasks__list > li').filter({ hasText: `#${firstTask.id} ·` })
    .getByRole('button', { name: 'Approve and apply to card' }).click();
  await expect.poll(async () => {
    const row = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
    return row.cards.find((card: any) => card.id === firstCard.id).versions.length;
  }).toBe(2);
  const approved = (await (await request.get(`/api/workshop/boards/${board.id}`)).json()).board;
  const version = approved.cards.find((card: any) => card.id === firstCard.id).versions[1];
  expect(version.content).toBe(draft.result.content);
  expect(version.source_receipt.task_id).toBe(firstTask.id);
  expect(version.source_receipt.models.length).toBeGreaterThan(0);
  expect(approved.cards.find((card: any) => card.id === secondCard.id).versions).toHaveLength(1);
});

test('WP10 synthetic local jobs survive a disposable hub process restart', async ({ browser, request }) => {
  test.setTimeout(240_000);
  const port = await freePort();
  const dest = `http://127.0.0.1:${port}`;
  const dataRoot = await mkdtemp(join(tmpdir(), 'nerva-wp10-restart-'));
  const token = `wp10-${randomUUID()}`;
  const auth = { 'X-Admin-Token': token };
  const repo = resolve(process.cwd(), '..');
  const python = process.env.E2E_PYTHON || join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  let interruptedCalls = 0;
  const modelServer = createHttpServer((req, res) => {
    res.setHeader('Content-Type', 'application/json');
    if (req.method === 'GET' && req.url === '/api/tags') {
      res.end(JSON.stringify({ models: [{ name: 'fixture:latest' }] })); return;
    }
    if (req.method === 'POST' && req.url === '/api/show') {
      res.end(JSON.stringify({ model_info: { 'general.architecture': 'llama' }, parameters: 'num_ctx 8192' })); return;
    }
    if (req.method === 'POST' && req.url === '/api/generate') {
      let raw = '';
      req.on('data', chunk => { raw += chunk.toString(); });
      req.on('end', () => {
        const prompt = String(JSON.parse(raw).prompt || '');
        if (prompt.includes('different synthetic note for interruption testing')) {
          interruptedCalls++;
          return; // Hold the local request until this disposable hub process is stopped.
        }
        res.end(JSON.stringify({ response: 'A rewritten synthetic project note.', done: true, done_reason: 'stop' }));
      });
      return;
    }
    res.statusCode = 404; res.end('{}');
  });
  await new Promise<void>(ok => modelServer.listen(0, '127.0.0.1', ok));
  const modelPort = (modelServer.address() as { port: number }).port;
  const fixtureEnv = { ...process.env, JARVIS_TESTING: '1', JARVIS_HOME: dataRoot, JARVIS_PORT: String(port),
    JARVIS_ADMIN_TOKEN: token, JARVIS_USER_TOKEN: token, JARVIS_LOG_LEVEL: 'warning',
    JARVIS_AUX_ONESHOT_MODEL: 'fixture:latest', JARVIS_STRICT_LOCAL: '1',
    JARVIS_OLLAMA_URL: `http://127.0.0.1:${modelPort}`, JARVIS_LM_STUDIO_URL: 'http://127.0.0.1:9',
    JARVIS_LLM_WARMUP: '0', PYTHON_DOTENV_DISABLED: '1', NO_PROXY: '127.0.0.1,localhost,::1' };
  execFileSync(python, ['-c', 'from agents.core import settings_db; from agents.core.llm.physical_local import ollama_local_selector; settings_db.init_db(force=True); settings_db.put_category("llm", {"backend_type":"ollama","default_model":ollama_local_selector("fixture:latest"),"cloud_fallback":"never","tool_loop_enabled":False})'],
    { cwd: repo, env: fixtureEnv, windowsHide: true });
  const start = () => spawn(python, ['serve.py'], { cwd: repo, windowsHide: true,
    env: fixtureEnv,
    stdio: 'ignore' });
  const ready = async () => {
    for (let attempt = 0; attempt < 120; attempt++) {
      try { if ((await request.get(`${dest}/status`, { timeout: 1000 })).ok()) return; } catch { /* starting */ }
      await new Promise(ok => setTimeout(ok, 500));
    }
    throw new Error('Disposable hub did not become ready');
  };
  let hub = start();
  try {
    await ready();
    const boardResponse = await request.post(`${dest}/api/workshop/boards`, { headers: auth,
      data: { title: `Restart synthetic ${randomUUID().slice(0, 8)}` } });
    expect(boardResponse.status()).toBe(201);
    const board = (await boardResponse.json()).board;
    const cardResponse = await request.post(`${dest}/api/workshop/boards/${board.id}/cards`, { headers: auth,
      data: { title: 'Restart card', kind: 'markdown', content: 'Initial restart card.' } });
    const card = (await cardResponse.json()).card;
    const base = `${dest}/api/workshop/boards/${board.id}/tasks`;
    const completedLaunch = await request.post(base, { headers: auth,
      data: { card_id: card.id, instruction: 'Rewrite this as a short synthetic project note.' } });
    expect(completedLaunch.status()).toBe(201);
    const completedId = (await completedLaunch.json()).task.id;
    let completed: any;
    for (let attempt = 0; attempt < 100; attempt++) {
      completed = (await (await request.get(`${base}/${completedId}`, { headers: auth })).json()).task;
      if (['done', 'failed'].includes(completed.status)) break;
      await new Promise(ok => setTimeout(ok, 1000));
    }
    expect(completed.status).toBe('done');
    expect(completed.result.source_receipt.models.length).toBeGreaterThan(0);
    const interruptedLaunch = await request.post(base, { headers: auth,
      data: { card_id: card.id, instruction: 'Produce a different synthetic note for interruption testing.' } });
    expect(interruptedLaunch.status()).toBe(201);
    const interruptedId = (await interruptedLaunch.json()).task.id;
    expect(interruptedId).not.toBe(completedId);
    await expect.poll(() => interruptedCalls).toBeGreaterThan(0);
    const callsBeforeRestart = interruptedCalls;
    const exited = new Promise<void>(resolve => hub.once('exit', () => resolve()));
    hub.kill();
    await exited;
    hub = start();
    await ready();
    const reopened = (await (await request.get(`${base}/${completedId}`, { headers: auth })).json()).task;
    const interrupted = (await (await request.get(`${base}/${interruptedId}`, { headers: auth })).json()).task;
    expect(reopened.status).toBe('done');
    expect(reopened.result.content).toBe(completed.result.content);
    expect(interrupted.status).toBe('interrupted');
    expect(interrupted.result).toBeNull();
    expect(interruptedCalls).toBe(callsBeforeRestart);
    const profile = await browser.newContext({ serviceWorkers: 'block' });
    try {
      await profile.addInitScript(value => {
        localStorage.setItem('hud.admin_token', value);
        localStorage.setItem('hud.user_token', value);
        localStorage.setItem('hud.firstrun.dismissed', '1');
      }, token);
      const page = await profile.newPage();
      await page.goto(`${dest}/v2/workshop`);
      await page.getByLabel('Board', { exact: true }).selectOption(board.id);
      const taskPanel = page.locator('details').filter({ has: page.locator('summary').getByText('Board tasks', { exact: true }) });
      if (!await taskPanel.evaluate(element => element.hasAttribute('open')))
        await taskPanel.locator(':scope > summary').click();
      const tasks = page.locator('.n-ws-tasks');
      await expect(tasks.getByText(`#${completedId} · Restart card · done`)).toBeVisible();
      await expect(tasks.getByText(`#${interruptedId} · Restart card · interrupted`)).toBeVisible();
      await tasks.locator('.n-ws-tasks__list > li').filter({ hasText: `#${completedId} ·` })
        .getByRole('button', { name: 'Approve and apply to card' }).click();
      await expect.poll(async () => {
        const row = (await (await request.get(`${dest}/api/workshop/boards/${board.id}`, { headers: auth })).json()).board;
        return row.cards[0].versions.length;
      }).toBe(2);
      const applied = (await (await request.get(`${dest}/api/workshop/boards/${board.id}`, { headers: auth })).json()).board;
      expect(applied.cards[0].versions[1].source_receipt.task_id).toBe(completedId);
      expect(applied.cards[0].versions[1].content).toBe(completed.result.content);
      if (!await taskPanel.evaluate(element => element.hasAttribute('open')))
        await taskPanel.locator(':scope > summary').click();
      await tasks.locator('.n-ws-tasks__list > li').filter({ hasText: `#${interruptedId} ·` })
        .getByRole('button', { name: 'Cancel task' }).click();
      await expect(tasks.getByText(`#${interruptedId} · Restart card · cancelled`)).toBeVisible();
    } finally { await profile.close(); }
  } finally {
    hub.kill();
    modelServer.closeAllConnections();
    modelServer.close();
  }
});
