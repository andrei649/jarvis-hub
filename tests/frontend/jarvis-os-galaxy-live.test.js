import fs from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { JSDOM } from 'jsdom';
import { escapeHtml } from '../../apps/jarvis-os/public/js/templates.js';
import { obsidianOpenUri } from '../../apps/jarvis-os/public/js/obsidian-source.js';
import { hydrateServerBrainDataset } from '../../apps/jarvis-os/public/js/brain-data.js';

const root = path.resolve(import.meta.dirname, '../../apps/jarvis-os/public');
let dom, app, status, brain, calls, resets;

beforeEach(() => {
  dom = new JSDOM(fs.readFileSync(path.join(root, 'index.html'), 'utf8'),
    { runScripts: 'outside-only', url: 'http://localhost:8080/os/?note=Inbox%2FOne.md' });
  dom.window.HUB = true;
  dom.window.hydrateServerBrainDataset = hydrateServerBrainDataset;
  dom.window.hubRowsHtml = () => '';
  dom.window.filterRowsHtml = () => '';
  dom.window.sourceCardsHtml = () => '';
  const source = fs.readFileSync(path.join(root, 'js/main.js'), 'utf8')
    .replace(/^import .*;\r?\n/gm, '')
    .replace(/window.addEventListener\("DOMContentLoaded",[\s\S]*$/, 'window.App = JarvisOSApp;');
  dom.window.eval(source);
  app = Object.create(dom.window.App.prototype);
  app.dataset = hydrateServerBrainDataset({ nodes: [], edges: [], brandTitle: 'Nerva Galaxy' });
  resets = [];
  app.galaxy = { focusedIndex: null, setDataset: (data) => { resets.push(data.nodes.length); app.galaxy.focusedIndex = null; },
    focusNode: (index) => { app.galaxy.focusedIndex = index; } };
  status = { ok: true, vaultMode: 'andrei_os', vaultAvailable: true, indexReady: true,
    indexedNotes: 1, filteredNotes: 474, lastIndexedAt: 'one', vaultPath: 'My Vault', providers: {}, ollama: {} };
  brain = { ok: true, mode: 'andrei_os', brandTitle: 'My Vault', vaultLabel: 'My Vault',
    nodes: [{ index: 0, title: 'One', relPath: 'Inbox/One.md' }], edges: [] };
  calls = [];
  dom.window.apiGet = async (route) => {
    calls.push(route);
    return { ok: true, json: async () => route.startsWith('/status') ? status : brain };
  };
});

afterEach(() => dom.window.close());

it('explains only known filter counts and clears them when the index becomes unavailable', async () => {
  const note = dom.window.document.getElementById('vault-coverage-note');
  status.filterReasons = { privacy: 2, format: 1, 'private-name.md': 1 };
  await app.refreshAIStatus();
  expect(note.textContent).toContain('Privacy setting · 2');
  expect(note.textContent).toContain('Unreadable format · 1');
  expect(note.textContent).not.toContain('private-name.md');
  status.filterReasons = { privacy: 1, format: 3 };
  status.unreadNotes = [{ path: 'Recipes/Soup.md', reason: 'format' }, { path: '<img src=x>.md', reason: 'format' },
    { path: 'Diary.md', reason: 'privacy-is-never-sent' }];
  await app.refreshAIStatus();
  expect([...note.querySelectorAll('li')].map((li) => li.textContent)).toEqual(['Recipes/Soup.md', '<img src=x>.md', 'and 1 more']);
  expect(note.querySelector('img')).toBe(null);
  status = { ...status, filteredNotes: 0, filterReasons: {} };
  await app.refreshAIStatus();
  expect(note.textContent).not.toContain('Privacy setting');
  status.indexReady = false;
  await app.refreshAIStatus();
  expect(note.hidden).toBe(true);
  expect(dom.window.document.getElementById('vault-coverage').hidden).toBe(true);
});

it('keeps a late file response with the note that requested it', async () => {
  Object.assign(dom.window, { escapeHtml, obsidianOpenUri });
  let finish;
  dom.window.apiGet = () => new Promise(resolve => { finish = resolve; });
  const first = { title: 'Plan', category: 'Notes', relPath: 'April/Plan.md', cloudEvicted: true };
  const pending = app._renderInspectorNode(first, []);
  await app._renderInspectorNode({ ...first, relPath: 'May/Plan.md', cloudEvicted: false, body: 'May text' }, []);
  finish({ json: async () => ({ ok: true, body: 'April text' }) });
  await pending;
  expect(dom.window.document.getElementById('inspector-body-content').textContent).toBe('May text');
  expect(first.body).toBe('April text');
});

it('uses an exact note path before a colliding title and still accepts title links', async () => {
  brain.nodes = [
    { index: 0, title: 'Inbox/One.md', relPath: 'Other.md' },
    { index: 1, title: 'One', relPath: 'Inbox/One.md' },
  ];
  status.lastIndexedAt = 'collision';
  await app.refreshAIStatus();
  expect(app.galaxy.focusedIndex).toBe(1);

  app._deepLinkApplied = false;
  app.galaxy.focusedIndex = null;
  dom.window.history.replaceState({}, '', '/os/?note=One');
  app._applyUrlDeepLink();
  expect(app.galaxy.focusedIndex).toBe(1);
});

it('selects a specific matching note, returns to search and drops stale choices', async () => {
  const { document, KeyboardEvent, Event } = dom.window;
  const input = document.getElementById('brain-search');
  const card = document.getElementById('inspector-card');
  const press = (key) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
  brain.nodes = ['April', 'May'].map((month, index) => ({ index, title: '<Plan>', relPath: month + '/Plan.md' }));
  app.galaxy.search = (query) => app.dataset.nodes.filter(n => n.title.includes(query));
  app._bindBrainSearch();
  await app.refreshAIStatus();
  input.focus();
  input.value = 'Plan';
  input.dispatchEvent(new Event('input'));
  expect(input.getAttribute('aria-expanded')).toBe('true');
  press('ArrowDown');
  const choice = document.getElementById(input.getAttribute('aria-activedescendant'));
  expect(choice.textContent).toContain('<Plan>');
  expect(choice.textContent).toContain('May/Plan.md');
  expect(choice.getAttribute('aria-selected')).toBe('true');
  brain.nodes.reverse();
  status.lastIndexedAt = 'reordered';
  await app.refreshAIStatus();
  expect(document.getElementById(input.getAttribute('aria-activedescendant')).textContent).toContain('May');
  press('Enter');
  expect(app.galaxy.focusedIndex).toBe(1);
  expect(document.activeElement).toBe(card);
  press('Escape');
  expect(document.activeElement).toBe(input);
  brain.nodes.shift();
  status.lastIndexedAt = 'two';
  await app.refreshAIStatus();
  expect(document.querySelectorAll('#brain-matches [role=option]')).toHaveLength(1);
  expect(document.getElementById('brain-matches').textContent).not.toContain('May');
  document.querySelector('#brain-matches [role=option]').click();
  expect(app.galaxy.focusedIndex).toBe(0);
  press('Escape');
  status.vaultAvailable = false;
  await app.refreshAIStatus();
  expect(input.getAttribute('aria-expanded')).toBe('false');
  expect(input.hasAttribute('aria-activedescendant')).toBe(false);
  expect(document.getElementById('brain-matches').textContent).toBe('');
});

it('loads the first real graph, keeps unchanged graphs, and refreshes changed notes', async () => {
  await app.refreshAIStatus();
  expect(resets).toEqual([1]);
  expect(app.galaxy.focusedIndex).toBe(0);
  expect(dom.window.document.getElementById('brand-title').textContent).toBe('Nerva Galaxy');
  expect(dom.window.document.getElementById('galaxy-stats-subtitle').textContent).toContain('1 nodes');
  expect(dom.window.document.getElementById('vault-coverage').textContent).toContain('474 filtered');
  expect(dom.window.document.getElementById('mobile-galaxy-summary').textContent).toBe('Notes indexed · 1');
  await app.refreshAIStatus();
  expect(resets).toEqual([1]);
  status = { ...status, indexedNotes: 2, lastIndexedAt: 'two' };
  brain = { ...brain, nodes: [...brain.nodes, { index: 1, title: 'Two', relPath: 'Inbox/Two.md' }] };
  await app.refreshAIStatus();
  expect(resets).toEqual([1, 2]);
  expect(app.galaxy.focusedIndex).toBe(0);
  expect(calls.filter((route) => route === '/brain')).toHaveLength(2);
});

it('clears private notes on disconnection and recovers without ever loading demo data', async () => {
  await app.refreshAIStatus();
  status = { ...status, vaultAvailable: false, vaultMode: 'demo_550', indexReady: false };
  await app.refreshAIStatus();
  expect(app.dataset.nodes).toHaveLength(0);
  expect(resets).toEqual([1, 0]);
  expect(dom.window.document.getElementById('galaxy-state-message').textContent).toMatch(/disconnected/i);
  status = { ...status, vaultAvailable: true, vaultMode: 'andrei_os', indexReady: true, lastIndexedAt: 'two' };
  brain = { ...brain, nodes: [{ index: 0, title: 'Vault', isHub: true, relPath: '' }] };
  await app.refreshAIStatus();
  expect(app.dataset.nodes).toHaveLength(0);
  expect(dom.window.document.getElementById('galaxy-state-message').textContent).toMatch(/no visible notes/i);
  brain = { ...brain, nodes: [{ index: 0, title: 'One', relPath: 'Inbox/One.md' }] };
  status = { ...status, indexedNotes: 1, lastIndexedAt: 'three' };
  await app.refreshAIStatus();
  expect(app.dataset.nodes).toHaveLength(1);
  expect(app.galaxy.focusedIndex).toBe(0);
  expect(dom.window.document.getElementById('galaxy-state-message').hidden).toBe(true);

  // A brief disconnect can affect only the graph request between two identical status polls.
  const connected = brain;
  brain = { ok: true, mode: 'demo_550' };
  await app.loadServerBrain();
  expect(app.dataset.nodes).toHaveLength(0);
  brain = connected;
  await app.refreshAIStatus();
  expect(app.dataset.nodes[0]?.relPath).toBe('Inbox/One.md');
});

it('rejects a late graph response after the vault disappears', async () => {
  let release;
  dom.window.apiGet = async (route) => route.startsWith('/status')
    ? { ok: true, json: async () => status }
    : { ok: true, json: () => new Promise(resolve => { release = resolve; }) };
  const loading = app.refreshAIStatus();
  await new Promise(resolve => setTimeout(resolve, 0));
  status = { ...status, vaultAvailable: false, vaultMode: 'demo_550', indexReady: false };
  await app.refreshAIStatus();
  release(brain);
  await loading;
  expect(app.dataset.nodes).toHaveLength(0);
  expect(resets).toEqual([]);
  expect(dom.window.document.getElementById('vault-sync-now').hidden).toBe(true);
});

it('clears stale notes on graph failure and retries the same index revision', async () => {
  await app.refreshAIStatus();
  status = { ...status, lastIndexedAt: 'two' };
  dom.window.apiGet = async (route) => route.startsWith('/status')
    ? { ok: true, json: async () => status }
    : { ok: false, json: async () => ({ ok: false }) };
  await app.refreshAIStatus();
  expect(app.dataset.nodes).toHaveLength(0);
  expect(dom.window.document.getElementById('galaxy-state-message').textContent).toMatch(/could not load/i);
  dom.window.apiGet = async (route) => ({ ok: true, json: async () => route.startsWith('/status') ? status : brain });
  await app.refreshAIStatus();
  expect(app.dataset.nodes).toHaveLength(1);
});

it('links Nerva Home through the hub root path', () => {
  const meta = dom.window.document.createElement('meta');
  meta.name = 'jarvis-os-hub';
  meta.content = '/nerva';
  dom.window.document.head.appendChild(meta);
  dom.window.eval(fs.readFileSync(path.join(root, 'js/api.js'), 'utf8')
    .replace(/^export /gm, '') + '\nwindow.applyHubMode = applyBackendMode;');
  dom.window.applyHubMode();
  const link = dom.window.document.getElementById('hub-cockpit-link');
  expect(link.hidden).toBe(false);
  expect(link.getAttribute('href')).toBe('/nerva/v2/cockpit');
  expect(dom.window.document.getElementById('mobile-home-link').getAttribute('href')).toBe(link.getAttribute('href'));
});

it('offers a review link only for hydrated hub Markdown notes with a valid source ID', async () => {
  const { document } = dom.window;
  const sourceId = 'a'.repeat(64);
  const note = { index: 0, title: 'Private title', category: 'Notes', relPath: 'Private/Note.md',
    body: 'Private body', obsidianSource: { vault: 'Vault', file: 'Private/Note.md', readable: true }, workshopSourceId: sourceId };
  brain.nodes = [note];
  status.lastIndexedAt = 'new';
  await app.refreshAIStatus();
  expect(app.dataset.nodes[0].workshopSourceId).toBe(sourceId);

  const meta = document.createElement('meta');
  meta.name = 'jarvis-os-hub';
  meta.content = '/nerva/';
  document.head.appendChild(meta);
  dom.window.eval(fs.readFileSync(path.join(root, 'js/api.js'), 'utf8')
    .replace(/^export /gm, '') + '\nwindow.hubPageUrl = hubPageUrl;');
  Object.assign(dom.window, { escapeHtml, obsidianOpenUri });
  await app._renderInspectorNode(app.dataset.nodes[0], []);
  const link = [...document.querySelectorAll('#inspector-card a')]
    .find(a => a.textContent.trim() === 'Use in Workshop');
  expect(link).toBeTruthy();
  expect(link.getAttribute('href')).toBe(`/nerva/v2/workshop#galaxy-note=${sourceId}`);
  expect(link.hasAttribute('target')).toBe(false);
  expect(link.parentElement.textContent).toContain('Review the note before attaching it.');
  expect(link.outerHTML).not.toMatch(/Private|Vault|Note\.md/);
  expect(document.querySelector('#inspector-card').textContent).toContain('Open in Obsidian');
});

it('keeps Workshop review unavailable for invalid IDs, non-Markdown nodes, and standalone', async () => {
  const { document } = dom.window;
  Object.assign(dom.window, { escapeHtml, obsidianOpenUri, hubPageUrl: path => `/nerva${path}` });
  const node = { title: 'Note', category: 'Notes', relPath: 'Note.md', workshopSourceId: 'A'.repeat(64) };
  const review = () => [...document.querySelectorAll('#inspector-card a')]
    .find(a => a.textContent.trim() === 'Use in Workshop');
  await app._renderInspectorNode(node, []);
  expect(review()).toBeUndefined();
  await app._renderInspectorNode({ ...node, relPath: 'Folder', workshopSourceId: 'a'.repeat(64) }, []);
  expect(review()).toBeUndefined();
  dom.window.HUB = false;
  await app._renderInspectorNode({ ...node, workshopSourceId: 'a'.repeat(64) }, []);
  expect(review()).toBeUndefined();
});

it('toggles phone panels with an accessible expanded state', () => {
  app._setMobileGalaxyPanel('notes');
  expect(dom.window.document.body.dataset.mobilePanel).toBe('notes');
  expect(dom.window.document.getElementById('mobile-notes-toggle').getAttribute('aria-expanded')).toBe('true');
  app._setMobileGalaxyPanel('controls');
  expect(dom.window.document.getElementById('mobile-notes-toggle').getAttribute('aria-expanded')).toBe('false');
  expect(dom.window.document.getElementById('mobile-controls-toggle').getAttribute('aria-expanded')).toBe('true');
  app._setMobileGalaxyPanel(null);
  expect(dom.window.document.getElementById('mobile-controls-toggle').getAttribute('aria-expanded')).toBe('false');
});

it('offers direct Robot and House 3D scene entries in the notes panel', () => {
  const opened = [];
  app.openRobotWorkshop = (animate) => opened.push(['robot', animate]);
  app.openHouseWorkshop = (animate) => opened.push(['house', animate]);
  app._bindGlobalControls();
  dom.window.document.getElementById('open-robot-scene').click();
  dom.window.document.getElementById('open-house-scene').click();
  expect(opened).toEqual([['robot', false], ['house', false]]);
});
