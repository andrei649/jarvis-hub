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
