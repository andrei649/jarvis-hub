/* H206, H445 — the memory map in a real browser over the real hub: move around the canvas, edit and
   delete entities on it, and see a refused, failed or unanswered delete for what it is; read
   what it learned oldest first, and edit, forget and archive it by the exact id of its node.
   The hub runs on a disposable home with the action kernel on, and is really restarted. */
import { expect, test, type Locator, type Page } from '@playwright/test';
import { PORT } from '../playwright.memory-graph.config';
import { MemoryGraphHub } from './support/memory-graph-hub';

const hub = new MemoryGraphHub(PORT);
const HEADERS = { 'X-User-Token': 'memory-map-user', 'X-Admin-Token': 'memory-map-admin' };
const api = (path: string, init: RequestInit = {}) =>
  fetch(`http://127.0.0.1:${PORT}${path}`, { ...init, headers: { ...HEADERS, 'Content-Type': 'application/json' } });
const post = async (path: string, body: unknown) => {
  const response = await api(path, { method: 'POST', body: JSON.stringify(body) });
  expect(response.status, await response.clone().text()).toBe(200);
  return response.json();
};
const entity = async (name: string) => {
  const response = await api('/api/kg/entities/' + encodeURIComponent(name));
  return response.ok ? (await response.json()).entity as { type: string; properties: Record<string, unknown> } : null;
};
const names = async () => ((await (await api('/api/kg/entities?limit=500')).json()).entities as { name: string }[]).map(e => e.name);

test.describe.configure({ mode: 'serial' });
test.beforeAll(async () => {
  test.setTimeout(150_000);
  await hub.start();
  await post('/api/kg/entities', { name: 'Boromir', type: 'person', properties: { rank: 'captain' } });
  await post('/api/kg/entities', { name: 'Faramir', type: 'person', properties: {} });
  await post('/api/kg/entities', { name: 'Gondor', type: 'place', properties: {} });
  await post('/api/kg/relations', { source: 'Boromir', relation: 'serves', target: 'Gondor' });
  await post('/api/kg/facts', { subject: 'Boromir', predicate: 'serves', object: 'Gondor' });
});
test.afterAll(async () => { await hub.discard(); });
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { localStorage.setItem('hud.firstrun.dismissed', '1'); localStorage.setItem('hud.seen', '1'); });
});

const canvas = (page: Page) => page.getByRole('group', { name: /^Memory graph canvas/ });
const node = (page: Page, name: string) => page.locator(`[data-node-id="m:${name}"]`);
const note = (page: Page) => page.getByRole('region', { name: 'Memory graph', exact: true }).getByRole('status').last();
async function open(page: Page) {
  await page.goto('/v2/memory', { waitUntil: 'domcontentloaded' });
  await expect(canvas(page)).toBeVisible();
  await canvas(page).scrollIntoViewIfNeeded();
}
async function choose(page: Page, name: string, action: string) {
  await node(page, name).click({ button: 'right' });
  await page.getByRole('menu', { name: `Actions for ${name}` }).getByRole('menuitem', { name: action }).click();
}
const view = async (svg: Locator) => (await svg.getAttribute('viewBox'))!.split(' ').map(Number);
const centre = async (target: Locator) => { const b = (await target.boundingBox())!; return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; };

test('the canvas is moved with the wheel, a drag, the keys and the buttons', async ({ page }) => {
  await open(page);
  const svg = canvas(page), mark = node(page, 'Boromir').locator('polygon');
  const start = await view(svg);

  // The wheel zooms about the pointer: the node under it stays under it.
  const before = await centre(mark);
  await page.mouse.move(before.x, before.y);
  await page.mouse.wheel(0, -300);
  await expect.poll(async () => (await view(svg))[2]).toBeLessThan(start[2]);
  const after = await centre(mark);
  expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeLessThan(3);

  // A drag on empty canvas carries the map with the pointer, one to one.
  const box = (await svg.boundingBox())!;
  const corner = { x: box.x + box.width - 30, y: box.y + box.height - 20 };
  await page.mouse.move(corner.x, corner.y);
  await page.mouse.down();
  await page.mouse.move(corner.x - 60, corner.y - 40, { steps: 5 });
  await page.mouse.up();
  const dragged = await centre(mark);
  expect(Math.abs(dragged.x - (after.x - 60))).toBeLessThan(3);
  expect(Math.abs(dragged.y - (after.y - 40))).toBeLessThan(3);

  await svg.focus();
  const placed = await view(svg);
  await page.keyboard.press('ArrowRight');
  await expect.poll(async () => (await view(svg))[0]).toBeGreaterThan(placed[0]);
  await page.keyboard.press('0');
  await expect.poll(() => view(svg)).toEqual(start);
  await page.getByRole('button', { name: 'Zoom in' }).click();
  await expect.poll(async () => (await view(svg))[2]).toBeLessThan(start[2]);
  await page.getByRole('button', { name: 'Reset view' }).click();
  await expect.poll(() => view(svg)).toEqual(start);
});

test('the actions of a node are reached and left with the keyboard alone', async ({ page }) => {
  await open(page);
  await node(page, 'Gondor').focus();
  await page.keyboard.press('Shift+F10');
  const menu = page.getByRole('menu', { name: 'Actions for Gondor' });
  await expect(menu.getByRole('menuitem').first()).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(menu.getByRole('menuitem', { name: 'Edit…' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(node(page, 'Gondor')).toBeFocused();
});

test('a menu asked for at the edge of the canvas or below it is whole, and leaves the canvas where it was', async ({ page }) => {
  await open(page);
  const inside = async (menu: Locator) => {
    await expect(menu).toBeVisible();
    const m = (await menu.boundingBox())!, c = (await canvas(page).boundingBox())!;
    expect(m.x).toBeGreaterThanOrEqual(c.x); expect(m.y).toBeGreaterThanOrEqual(c.y);
    expect(m.x + m.width).toBeLessThanOrEqual(c.x + c.width + 1); expect(m.y + m.height).toBeLessThanOrEqual(c.y + c.height + 1);
  };
  const place = (await canvas(page).boundingBox())!;
  // Drag Boromir into the lower right corner, then ask for its menu there.
  const mark = node(page, 'Boromir').locator('polygon'), from = await centre(mark);
  await page.mouse.move(place.x + 20, place.y + 60);
  await page.mouse.down();
  await page.mouse.move(place.x + 20 + (place.x + place.width - 24 - from.x), place.y + 60 + (place.y + place.height - 30 - from.y), { steps: 5 });
  await page.mouse.up();
  await mark.click({ button: 'right' });
  const menu = page.getByRole('menu', { name: 'Actions for Boromir' });
  await inside(menu);
  await page.keyboard.press('Escape');
  await page.getByRole('region', { name: 'Selected node' }).getByRole('button', { name: 'Actions for Boromir' }).click();
  await inside(menu);
  await menu.getByRole('menuitem', { name: 'Edit…' }).click();
  await expect(page.getByRole('dialog', { name: 'Edit Boromir' })).toBeVisible();
  expect(await canvas(page).evaluate(svg => svg.parentElement!.scrollTop)).toBe(0);
});

test('an entity edited on the canvas is what the hub stores, also after a restart', async ({ page }) => {
  test.setTimeout(180_000);
  await open(page);
  await choose(page, 'Boromir', 'Edit…');
  const dialog = page.getByRole('dialog', { name: 'Edit Boromir' });
  await dialog.getByLabel('Entity type').fill('steward');
  await dialog.getByLabel('Value of rank').fill('high warden');
  await dialog.getByRole('button', { name: 'Save' }).click();
  await expect(note(page)).toHaveText('Saved Boromir.');
  await expect(node(page, 'Boromir')).toHaveAccessibleName('Boromir, steward');
  expect(await entity('Boromir')).toMatchObject({ type: 'steward', properties: { rank: 'high warden' } });

  await hub.restart();
  expect(await entity('Boromir')).toMatchObject({ type: 'steward', properties: { rank: 'high warden' } });
  await open(page);
  await expect(node(page, 'Boromir')).toHaveAccessibleName('Boromir, steward');
});

test('an entity deleted on the canvas leaves the hub, and a starter entity does not return', async ({ page }) => {
  test.setTimeout(180_000);
  const mine = new Set(['Boromir', 'Faramir', 'Gondor']);
  const starter = (await names()).find(name => !mine.has(name))!;     // whatever the product plants
  await open(page);
  for (const name of ['Faramir', starter]) {
    await choose(page, name, 'Delete…');
    await page.getByRole('alertdialog').getByRole('button', { name: 'Delete memory' }).click();
    await expect(note(page)).toContainText(`Deleted ${name}`);
    await expect(node(page, name)).toHaveCount(0);
    expect(await entity(name)).toBeNull();
  }
  await hub.restart();
  const left = await names();
  expect(left).toContain('Boromir');
  expect(left).not.toContain('Faramir');
  expect(left).not.toContain(starter);
});

test('a delete that did not happen, was refused or was not answered is never shown as done', async ({ page }) => {
  await post('/api/kg/entities', { name: 'Denethor', type: 'person', properties: {} });
  await open(page);
  const dialog = page.getByRole('alertdialog');
  const confirm = dialog.getByRole('button', { name: 'Delete memory' });

  // Refused by the kernel: a halt. The words are the hub's, the entity stays.
  await post('/api/security/kill-switch', { scope: 'global', engage: true, reason: 'browser lane' });
  try {
    await choose(page, 'Boromir', 'Delete…');
    await confirm.click();
    await expect(dialog.getByRole('alert')).toContainText(/^Refused: kernel denied: .+ Nothing was changed\.$/);
  } finally { await post('/api/security/kill-switch', { scope: 'global', engage: false }); }
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(node(page, 'Boromir')).toBeVisible();
  expect(await entity('Boromir')).not.toBeNull();

  // Gone meanwhile: nothing was deleted by this click, and the map is refreshed on request.
  await api('/api/kg/entities/Denethor', { method: 'DELETE' });
  await choose(page, 'Denethor', 'Delete…');
  await confirm.click();
  await expect(dialog.getByRole('alert')).toContainText('nothing was deleted');
  await expect(note(page)).not.toContainText('Deleted Denethor');
  await dialog.getByRole('button', { name: 'Refresh map' }).click();
  await expect(node(page, 'Denethor')).toHaveCount(0);

  // The hub deleted it but the reply was lost: "unknown", and the reloaded map shows the truth.
  await page.route('**/api/kg/entities/Gondor', async route => { await route.fetch(); await route.abort('connectionreset'); });
  await choose(page, 'Gondor', 'Delete…');
  await confirm.click();
  await expect(dialog.getByRole('alert')).toContainText('The result is unknown');
  expect(await entity('Gondor')).toBeNull();
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(node(page, 'Gondor')).toHaveCount(0);
});

/* ── H445 ─────────────────────────────────────────────────────────────────── */
type Learned = { id: string; kind: string; label: string; text?: string; learned?: boolean; epoch: number | null };
const learned = async () => ((await (await api('/api/learning/graph')).json()).nodes as Learned[]).filter(n => n.kind === 'memory' || n.learned);
const entry = (page: Page, id: string) => page.locator(`[data-node-id="${id.startsWith('skill:') ? 's:' + id.slice(6) : 'n:' + id}"]`);
const selected = (page: Page) => page.getByRole('region', { name: 'Selected node' });
const asAdmin = (page: Page) => page.addInitScript(() => localStorage.setItem('hud.admin_token', 'memory-map-admin'));
async function act(page: Page, id: string, action: string) {
  await entry(page, id).focus();                       // nodes may lie close together: the keyboard names one exactly
  await page.keyboard.press('Shift+F10');
  await page.getByRole('menu', { name: /^Actions for/ }).getByRole('menuitem', { name: action }).click();
}

test('what it learned is on the map, entities, facts and skills in one order, oldest first', async ({ page }) => {
  await asAdmin(page);
  // Curated memory ships switched off: the owner turns it on, as Settings does.
  const on = await api('/api/admin/settings/cognition', { method: 'PUT', body: JSON.stringify({ values: { enabled: true, memory_enabled: true } }) });
  expect(on.status, await on.clone().text()).toBe(200);
  for (const value of ['the tower keeps a red lantern', 'the west gate sticks in winter'])
    await post('/api/dashboard/today/entries', { store: 'memory', value });
  const nodes = await learned();
  expect(nodes.filter(n => n.id.startsWith('skill:'))).toHaveLength(2);
  await open(page);
  for (const n of nodes) await expect(entry(page, n.id)).toBeVisible();

  await page.getByRole('button', { name: 'Oldest to newest' }).click();
  const list = page.getByRole('region', { name: 'Learned, oldest first' });
  const rows = (await list.locator('ol button[aria-pressed]').allTextContents());
  const dated = ((await (await api('/api/learning/graph')).json()).nodes as Learned[]).filter(n => n.epoch !== null).map(n => n.text && n.kind === 'memory' ? n.text : n.label);
  expect(rows).toEqual(dated);
  expect(rows.indexOf('the tower keeps a red lantern')).toBeLessThan(rows.indexOf('the west gate sticks in winter'));
  await list.getByRole('button', { name: 'the west gate sticks in winter', exact: true }).click();
  await expect(selected(page)).toContainText(nodes.find(n => n.text === 'the west gate sticks in winter')!.id);
});

test('a fact and a skill are edited, forgotten and archived by the exact id of their node', async ({ page }) => {
  test.setTimeout(180_000);
  await asAdmin(page);
  const before = await learned();
  const lantern = before.find(n => n.text?.includes('lantern'))!, gate = before.find(n => n.text?.includes('gate'))!;
  const garden = before.find(n => n.id.startsWith('skill:Water'))!, notes = before.find(n => n.id.startsWith('skill:Tidy'))!;
  await open(page);

  await act(page, lantern.id, 'Edit…');
  await page.getByRole('textbox', { name: 'Learned text' }).fill('the tower keeps a green lantern');
  await page.getByRole('dialog').getByRole('button', { name: 'Save' }).click();
  await expect(note(page)).toContainText('Saved');
  await expect(entry(page, lantern.id)).toHaveCount(0);            // a fact's id is the digest of its text
  expect((await learned()).map(n => n.text)).toContain('the tower keeps a green lantern');

  await act(page, gate.id, 'Forget…');
  await page.getByRole('alertdialog').getByRole('button', { name: 'Forget' }).click();
  await expect(entry(page, gate.id)).toHaveCount(0);

  await act(page, notes.id, 'Edit SKILL.md…');
  const file = page.getByRole('textbox', { name: 'SKILL.md' });
  await expect(file).not.toHaveValue('');
  await file.fill((await file.inputValue()) + '\nClose the notes when they are tidy.\n');
  await page.getByRole('dialog').getByRole('button', { name: 'Save' }).click();
  await expect(note(page)).toContainText('Saved');
  const stored = (await (await api('/api/dashboard/today/entries/' + encodeURIComponent(notes.id))).json()).entry;
  expect(stored.content).toContain('Close the notes when they are tidy.');

  // A pinned skill stays, and the dialog says how to let it go; unpinned, its folder is kept in the archive.
  const pin = (pinned: boolean) => post('/api/skills/pin', { skill: garden.label, pinned });
  await pin(true);
  await open(page);
  await act(page, garden.id, 'Archive…');
  const dialog = page.getByRole('alertdialog');
  await dialog.getByRole('button', { name: 'Archive' }).click();
  await expect(dialog.getByRole('alert')).toContainText('unpin it first');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(entry(page, garden.id)).toBeVisible();
  await pin(false);
  await act(page, garden.id, 'Archive…');
  await dialog.getByRole('button', { name: 'Archive' }).click();
  await expect(note(page)).toContainText(/Archived .+ Its folder is in /);
  await expect(entry(page, garden.id)).toHaveCount(0);

  await hub.restart();
  const left = await learned();
  expect(left.map(n => n.id)).toContain(notes.id);
  expect(left.map(n => n.id)).not.toContain(garden.id);
  const said = left.filter(n => n.kind === 'memory').map(n => n.text);
  expect(said).toContain('the tower keeps a green lantern');
  expect(said.join()).not.toMatch(/red lantern|west gate/);
});
