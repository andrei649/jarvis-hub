/* Opt-in, disposable local Workspace principals and packaged Chrome UI. */
import { randomUUID } from 'node:crypto';
import { mkdtemp, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { expect, test, type BrowserContext, type APIRequestContext } from '@playwright/test';

test.skip(process.env.WORKSHOP_LOCAL_ACCEPTANCE !== '1', 'Explicit disposable local acceptance only');
test.use({ channel: 'chrome', actionTimeout: 15_000 });

async function freePort(): Promise<number> {
  const server = createServer();
  await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok));
  const port = (server.address() as { port: number }).port;
  await new Promise<void>(ok => server.close(() => ok()));
  return port;
}

test('named publication is approved, rolled back and revoked across four real principals', async ({ browser, request }) => {
  test.setTimeout(240_000);
  const port = await freePort();
  const origin = `http://127.0.0.1:${port}`;
  const home = await mkdtemp(join(tmpdir(), 'nerva-wp17-named-'));
  const authToken = `wp17-${randomUUID()}`;
  const setupCode = `setup-${randomUUID()}`;
  const password = `Test-${randomUUID()}!`;
  const repo = resolve(process.cwd(), '..');
  const python = process.env.E2E_PYTHON || join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  const hub = spawn(python, ['serve.py'], { cwd: repo, windowsHide: true,
    env: { ...process.env, JARVIS_TESTING: '1', JARVIS_HOME: home, JARVIS_PORT: String(port),
      JARVIS_ADMIN_TOKEN: authToken, JARVIS_USER_TOKEN: authToken, JARVIS_LOG_LEVEL: 'warning',
      NERVA_WORKSPACE: '1', NERVA_WORKSPACE_SETUP_CODE: setupCode }, stdio: 'ignore' });
  const contexts: BrowserContext[] = [];
  try {
    let ready = false;
    for (let attempt = 0; attempt < 120; attempt++) {
      try { ready = (await request.get(`${origin}/status`, { timeout: 1000 })).ok(); } catch { /* start */ }
      if (ready) break;
      await new Promise(ok => setTimeout(ok, 500));
    }
    expect(ready, 'disposable hub starts').toBe(true);
    const admin = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
    const owner = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
    const recipient = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
    const outsider = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
    contexts.push(admin, owner, recipient, outsider);
    const setup = await admin.request.post(`${origin}/api/workspace/setup`, { data: {
      setup_code: setupCode, org_name: 'Disposable Workshop', name: 'Admin Reviewer',
      email: 'admin@synthetic.test', password, locale: 'en',
    } });
    expect(setup.status(), await setup.text()).toBe(201);
    const adminCsrf = (await setup.json()).csrf_token;
    const departmentId = (await (await admin.request.get(`${origin}/api/workspace/session`)).json()).departments[0].id;

    async function invite(context: BrowserContext, name: string, email: string): Promise<number> {
      const made = await admin.request.post(`${origin}/api/workspace/admin/users`, {
        headers: { 'X-CSRF-Token': adminCsrf },
        data: { name, email, role: 'member', department_ids: [departmentId] },
      });
      expect(made.status(), await made.text()).toBe(201);
      const item = await made.json();
      const token = new URL(item.invite_url).hash.slice(3);
      const accepted = await context.request.post(`${origin}/api/workspace/invites/accept`,
        { data: { token, password } });
      expect(accepted.status(), await accepted.text()).toBe(200);
      return item.user.id;
    }
    await invite(owner, 'Owner Author', 'owner@synthetic.test');
    const recipientId = await invite(recipient, 'Named Recipient', 'recipient@synthetic.test');
    await invite(outsider, 'Other Member', 'outsider@synthetic.test');
    expect((await (await owner.request.get(`${origin}/api/workspace/session`)).json()).authenticated).toBe(true);
    const boardTitle = `Named synthetic ${randomUUID().slice(0, 8)}`;
    const boardResponse = await owner.request.post(`${origin}/api/workshop/boards`, {
      headers: { 'X-Admin-Token': authToken }, data: { title: boardTitle },
    });
    expect(boardResponse.status()).toBe(201);
    const board = (await boardResponse.json()).board;
    const cardResponse = await owner.request.post(`${origin}/api/workshop/boards/${board.id}/cards`, {
      headers: { 'X-Admin-Token': authToken }, data: { title: 'Reviewed card', content: 'revision one' },
    });
    const card = (await cardResponse.json()).card;
    await owner.addInitScript(token => {
      localStorage.setItem('hud.admin_token', token);
      localStorage.setItem('hud.user_token', token);
      localStorage.setItem('hud.firstrun.dismissed', '1');
    }, authToken);
    const ownerPage = await owner.newPage();
    await ownerPage.goto(`${origin}/v2/workshop`);
    expect((await ownerPage.evaluate(async () => (await (await fetch('/api/workspace/session')).json()).authenticated))).toBe(true);
    if (await ownerPage.getByRole('button', { name: /continue to cockpit/i }).isVisible())
      await ownerPage.getByRole('button', { name: /continue to cockpit/i }).click();
    await ownerPage.getByLabel('Board', { exact: true }).selectOption(board.id);
    await ownerPage.getByText('Import or export a board', { exact: true }).click();
    await ownerPage.getByRole('button', { name: 'Preview copy' }).click();
    const panel = ownerPage.locator('.n-ws-publication');
    await expect(panel.getByLabel('Named Recipient (recipient@synthetic.test)')).toBeVisible();
    await panel.getByLabel('Named Recipient (recipient@synthetic.test)').check();
    const draftResponse = ownerPage.waitForResponse(r => r.url().endsWith('/api/workspace/workshop-publications')
      && r.request().method() === 'POST');
    await panel.getByRole('button', { name: 'Create private draft' }).click();
    const draft = await (await draftResponse).json();
    expect(draft.sha256).toMatch(/^[a-f0-9]{64}$/);
    const path = `${origin}/api/workspace/workshop-publications/${draft.publication_id}`;
    expect((await recipient.request.get(`${path}/download`)).status()).toBe(404);
    expect((await outsider.request.get(`${path}`)).status()).toBe(404);
    const activationResponse = ownerPage.waitForResponse(r => r.url().endsWith(`/${draft.publication_id}/activate`));
    await panel.getByRole('button', { name: 'Request approval for reviewed digest' }).click();
    const approval = await (await activationResponse).json();
    expect(approval.status).toBe('pending');

    const adminPage = await admin.newPage();
    async function approve(id: number) {
      await adminPage.goto(`${origin}/workspace/approvals/${id}`);
      const drawer = adminPage.getByRole('dialog');
      await expect(drawer.getByText(/Workshop named publication/)).toBeVisible();
      await drawer.getByRole('button', { name: 'Approve', exact: true }).click();
      await adminPage.getByRole('alertdialog', { name: 'Approve the request?' })
        .getByRole('button', { name: 'Approve', exact: true }).click();
      await expect.poll(async () => (await (await admin.request.get(`${origin}/api/workspace/approvals/${id}`)).json()).status)
        .toBe('approved');
    }
    await approve(approval.id);
    const recipientPage = await recipient.newPage();
    const outsiderPage = await outsider.newPage();
    await recipientPage.goto(`${origin}/workspace/workshop-publications`);
    await outsiderPage.goto(`${origin}/workspace/workshop-publications`);
    await expect(recipientPage.getByText(boardTitle)).toBeVisible();
    await expect(outsiderPage.getByText('No publications available.')).toBeVisible();
    const [download] = await Promise.all([
      recipientPage.waitForEvent('download'),
      recipientPage.getByRole('button', { name: 'Download approved copy' }).click(),
    ]);
    const firstCopy = await readFile((await download.path())!);
    expect(firstCopy.toString()).toContain('revision one');

    await owner.request.put(`${origin}/api/workshop/boards/${board.id}/cards/${card.id}`, {
      headers: { 'X-Admin-Token': authToken }, data: { content: 'revision two' },
    });
    await ownerPage.getByRole('button', { name: 'Preview copy' }).click();
    await panel.getByLabel('Add a revision to').selectOption(String(draft.publication_id));
    const secondResponse = ownerPage.waitForResponse(r => r.url().endsWith(`/${draft.publication_id}/revisions`));
    await panel.getByRole('button', { name: 'Add a revision to' }).click();
    const second = await (await secondResponse).json();
    const secondApprovalResponse = ownerPage.waitForResponse(r => r.url().endsWith(`/${draft.publication_id}/activate`));
    await panel.getByRole('button', { name: 'Request approval for reviewed digest' }).click();
    const secondApproval = await (await secondApprovalResponse).json();
    await approve(secondApproval.id);
    expect((await (await recipient.request.get(`${path}/download`)).body()).toString()).toContain('revision two');

    await panel.getByRole('button', { name: 'Refresh publications' }).click();
    const rollbackResponse = ownerPage.waitForResponse(r => r.url().endsWith(`/${draft.publication_id}/activate`));
    await panel.getByRole('button', { name: 'Request rollback to this approved revision' }).click();
    const rollbackApproval = await (await rollbackResponse).json();
    await approve(rollbackApproval.id);
    expect((await (await recipient.request.get(`${path}/download`)).body()).equals(firstCopy)).toBe(true);
    await panel.getByRole('button', { name: 'Refresh publications' }).click();
    await panel.getByRole('button', { name: 'Revoke future access' }).click();
    await expect.poll(async () => (await recipient.request.get(`${path}/download`)).status()).toBe(404);
    await recipientPage.getByRole('button', { name: 'Refresh' }).click();
    await expect(recipientPage.getByText('No publications available.')).toBeVisible();
    expect(firstCopy.toString()).toContain('revision one');
    expect((await outsider.request.get(`${path}/download`)).status()).toBe(404);
    expect(recipientId).toBeGreaterThan(0);
    expect(second.sha256).not.toBe(draft.sha256);
  } finally {
    for (const context of contexts) await context.close();
    hub.kill();
  }
});
