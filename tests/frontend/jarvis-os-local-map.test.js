import fs from 'node:fs';
import path from 'node:path';
import { JSDOM } from 'jsdom';
import { expect, it, vi } from 'vitest';
import { obsidianOpenUri } from '../../apps/jarvis-os/public/js/obsidian-source.js';

const root = path.resolve(import.meta.dirname, '../../apps/jarvis-os/public');

it('refreshes real note links, preserves the selected path and clears private data on disconnect', async () => {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'local-map.html'), 'utf8'), {
    runScripts: 'outside-only', pretendToBeVisual: true, url: 'http://localhost/os/',
  });
  const w = dom.window;
  const el = id => w.document.getElementById(id);
  const graph = { ok: true, connected: true, vault: 'Local', revision: 'first',
    notes: ['Private/<b>One</b>.md', 'Inbox/Two.md'], edges: [[0, 1]], unresolved: 0, unreadable: 0 };
  let reply = graph, tick, pick;
  const scene = {setData: vi.fn(), select: vi.fn(), filter: vi.fn(), fit: vi.fn(), showAllEdges: vi.fn()};
  w.createScene = (_canvas, select) => { pick = select; return scene; };
  w.folderColor = () => 'blue';
  w.obsidianOpenUri = obsidianOpenUri;
  w.matchMedia = () => ({matches: false});
  w.apiGet = vi.fn(async () => ({ok: true, json: async () => reply}));
  w.setInterval = (fn, ms) => { expect(ms).toBe(10000); tick = fn; };
  try {
    const code = fs.readFileSync(path.join(root, 'js/local-map.js'), 'utf8').replace(/^import .*;\r?\n/gm, '');
    w.eval(code);
    await vi.waitFor(() => expect(el('count').textContent).toBe('2'));
    expect(el('all-edges').checked).toBe(true);
    el('all-edges').click();
    expect(scene.showAllEdges).toHaveBeenCalledWith(false);
    pick(1);
    expect(el('open').href).toBe('obsidian://open?vault=Local&file=Inbox%2FTwo.md');
    expect(el('neighbors').textContent).toContain('<b>One</b>');
    expect(el('neighbors').querySelector('b')).toBeNull();
    reply = {...graph, revision: 'second', notes: ['Added.md', ...graph.notes], edges: [[1, 2], [2, 0]]};
    tick();
    await vi.waitFor(() => expect(el('count').textContent).toBe('3'));
    expect(el('links').textContent).toBe('2');
    expect(el('path').textContent).toBe('Inbox/Two.md');
    expect(el('neighbors').textContent).toContain('Added.md');
    expect(w.apiGet).toHaveBeenCalledWith('/local-map?since=first');
    reply = {ok: true, connected: false};
    tick();
    await vi.waitFor(() => expect(el('inspector').hidden).toBe(true));
    expect(scene.setData).toHaveBeenLastCalledWith([], []);
    expect(el('open').hasAttribute('href')).toBe(false);
    expect(w.document.body.textContent).not.toContain('Two.md');
    expect(w.localStorage.length).toBe(0);
    expect(w.apiGet.mock.calls.every(([url]) => url.startsWith('/local-map'))).toBe(true);
  } finally {
    w.close();
  }
});

it('renders full English copy when ?lang=en is passed without writing to localStorage', async () => {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'local-map.html'), 'utf8'), {
    runScripts: 'outside-only', pretendToBeVisual: true, url: 'http://localhost:4719/?view=local&lang=en',
  });
  const w = dom.window;
  const el = id => w.document.getElementById(id);
  let pick;
  w.createScene = (_canvas, select) => { pick = select; return {setData: vi.fn(), select: vi.fn(), filter: vi.fn(), fit: vi.fn(), showAllEdges: vi.fn()}; };
  w.folderColor = () => 'blue';
  w.obsidianOpenUri = obsidianOpenUri;
  w.matchMedia = () => ({matches: false});
  w.apiGet = vi.fn(async () => ({ok: true, json: async () => ({
    ok: true, connected: true, vault: 'Personal', revision: 'r1',
    notes: ['RootNote.md', 'Work/Plan.md'], edges: [[0, 1]], unresolved: 2, unreadable: 1,
  })}));
  w.setInterval = () => {};
  try {
    const code = fs.readFileSync(path.join(root, 'js/local-map.js'), 'utf8').replace(/^import .*;\r?\n/gm, '');
    w.eval(code);
    await vi.waitFor(() => expect(el('count').textContent).toBe('2'));
    expect(w.document.documentElement.lang).toBe('en');
    expect(w.document.querySelector('header h1').textContent).toBe('Memory Galaxy');
    expect(w.document.querySelector('header .badge').textContent).toBe('Local only');
    expect(w.document.querySelector('header .home').getAttribute('href')).toBe('./');
    expect(el('settings').textContent).toBe('Connect Obsidian');
    expect(el('list-title').textContent).toBe('Folders');
    expect(el('results').textContent).toContain('Vault root');
    expect(el('limits').textContent).toContain('Omitted 2 unresolved links');
    pick(0);
    expect(el('neighbors').textContent).toContain('Links to');
    expect(el('neighbors').textContent).toContain('Backlinks');
    expect(w.localStorage.length).toBe(0);
  } finally {
    w.close();
  }
});

it('says in English what the Romanian of the map lacks, and the rest in Romanian (H136)', async () => {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'local-map.html'), 'utf8'), {
    runScripts: 'outside-only', pretendToBeVisual: true, url: 'http://localhost/os/?view=local&lang=ro',
  });
  const w = dom.window;
  const el = id => w.document.getElementById(id);
  w.createScene = () => ({setData: vi.fn(), select: vi.fn(), filter: vi.fn(), fit: vi.fn(), showAllEdges: vi.fn()});
  w.folderColor = () => 'blue';
  w.obsidianOpenUri = obsidianOpenUri;
  w.matchMedia = () => ({matches: false});
  w.apiGet = vi.fn(async () => ({ok: true, json: async () => ({ ok: true, connected: true, vault: 'Personal', revision: 'r1',
    notes: ['RootNote.md', 'Work/Plan.md'], edges: [[0, 1]], unresolved: 2, unreadable: 1 })}));
  w.setInterval = () => {};
  try {
    const code = fs.readFileSync(path.join(root, 'js/local-map.js'), 'utf8').replace(/^import .*;\r?\n/gm, '')
      .replace('    folders: "Foldere",\n', '').replace('vaultRoot: "Rădăcina vaultului"', 'vaultRoot: " "');
    w.eval(code);
    await vi.waitFor(() => expect(el('count').textContent).toBe('2'));
    expect(el('list-title').textContent).toBe('Folders');
    expect(el('results').textContent).toContain('Vault root');
    expect(el('limits').textContent).toContain('Am omis 2 trimiteri');
  } finally {
    w.close();
  }
});

/** api.js as the hub serves it, over a hub that answers the map only to `accepts`, and other routes to anyone. */
function hubApi(saved, accepts) {
  const dom = new JSDOM('<head><meta name="jarvis-os-hub" content=""></head>', {
    runScripts: 'outside-only', url: 'http://localhost/os/?view=local',
  });
  const w = dom.window;
  for (const [key, value] of Object.entries(saved)) w.localStorage.setItem(key, value);
  w.eval(fs.readFileSync(path.join(root, 'js/api.js'), 'utf8').replace(/^export /gm, '')
    + '\nwindow.api = { apiGet, apiPost };');
  const sent = [];
  w.fetch = async (url, { method = 'GET', headers = {}, body } = {}) => {
    if (url === '/api/auth/session') return { ok: true, status: 200, json: async () => ({ signed_in: false }) };
    sent.push([method, url, headers['X-Admin-Token'], body]);
    const ok = !url.startsWith('/api/os/local-map') || accepts(headers);
    return { ok, status: ok ? 200 : 403, clone() { return this; }, json: async () => ({ ok, detail: '' }) };
  };
  return { api: w.api, sent, storage: w.localStorage, close: () => w.close() };
}

it('asks for the map with the owner token that the HUD keeps, and sends that token to no other route', async () => {
  const { api, sent, close } = hubApi({ 'hud.admin_token': 'owner' }, headers => headers['X-Admin-Token'] === 'owner');
  try {
    const choice = { folder: '/vault', includePrivate: true };
    expect((await api.apiPost('/local-map', choice)).ok).toBe(true);
    expect((await api.apiGet('/local-map?since=first')).ok).toBe(true);
    await api.apiGet('/status');
    const body = JSON.stringify(choice);
    expect(sent).toEqual([['POST', '/api/os/local-map', undefined, body], ['POST', '/api/os/local-map', 'owner', body],
      ['GET', '/api/os/local-map?since=first', 'owner', undefined], ['GET', '/api/os/status', undefined, undefined]]);
  } finally { close(); }
});

it('leaves an owner token at home where the map answers without one, and gives up where it is refused', async () => {
  const signedIn = hubApi({ 'hud.admin_token': 'old' }, headers => !headers['X-Admin-Token']);
  const refused = hubApi({ 'hud.admin_token': 'old' }, () => false);
  const guest = hubApi({ 'hud.user_token': 'guest' }, () => false);
  try {
    expect((await signedIn.api.apiGet('/local-map')).ok).toBe(true);
    expect(signedIn.sent).toEqual([['GET', '/api/os/local-map', undefined, undefined]]);
    for (const { api, sent } of [refused, guest]) {
      const before = sent.length;
      expect((await api.apiGet('/local-map')).status).toBe(403);
      expect((await api.apiGet('/local-map')).status).toBe(403);
      // A refused token is offered once, not again with each automatic refresh.
      expect(sent.slice(before).map(([, , token]) => token)).toEqual(sent === refused.sent ? [undefined, 'old', undefined] : [undefined, undefined]);
    }
  } finally { signedIn.close(); refused.close(); guest.close(); }
});

it('stops using an owner token that was taken out of this browser, and takes the one that replaced it', async () => {
  let current = 'owner';
  const { api, sent, storage, close } = hubApi({ 'hud.admin_token': current }, headers => headers['X-Admin-Token'] === current);
  try {
    expect((await api.apiGet('/local-map')).ok).toBe(true);
    storage.setItem('hud.admin_token', '');
    expect((await api.apiGet('/local-map')).status).toBe(403);
    storage.setItem('hud.admin_token', current = 'next');
    expect((await api.apiGet('/local-map')).ok).toBe(true);
    expect(sent.map(([, , token]) => token)).toEqual([undefined, 'owner', undefined, undefined, 'next']);
  } finally { close(); }
});
