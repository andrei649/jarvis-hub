/* H189: Ctrl K, a few words, Enter: the whole App opens the session, the project or the skill found,
   and a chat that would be lost stays. The ranking and the sources are src/nav/entity-search.test.tsx. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { resetPolling } from '../signals/poll';
import { SkillManagerPanel } from '../panels/skill-manager';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {}, status: 'idle' }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../gap', () => ({ FirstRunGate: () => null, ProjectsMode: () => null,
  ConsolePanel: ({ panelId }: { panelId: string }) => (panelId === 'skills' ? <SkillManagerPanel /> : <div>Panel {panelId}</div>) }));

const chats: Record<string, string> = { last: 'Last answer', atlas: 'The museum opens at nine' };
const board = (id: string, title: string) => ({ id, title, goal: '', instructions: '', style_preset: 'architect', context_refs: [], links: [], cards: [], created_at: 1, updated_at: 2 });
let boards: Record<string, ReturnType<typeof board>>;
let calls: string[];
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const view = (id: string) => ({ session: id, session_instance: `i-${id}`, turns: [{ role: 'assistant', content: chats[id] }] });
const skill = (name: string) => ({ name, description: '', category: '', disabled: false, disabled_channels: [], commands: [] });

beforeEach(() => {
  cleanup(); resetPolling(); localStorage.clear(); sessionStorage.clear(); localStorage.setItem('hud.seen', '1');
  boards = { b1: board('b1', 'Garden shed'), b2: board('b2', 'Museum visit') };
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const { pathname } = new URL(String(input), 'http://hub.test');
    calls.push(`${init?.method || 'GET'} ${pathname}`);
    if (pathname === '/memory') return json(200, view('last'));
    if (pathname === '/sessions/page') return json(200, { sessions: [{ id: 'last', instance_id: 'i-last', title: 'Groceries' }], next_cursor: null });
    if (pathname === '/sessions/resolve') {
      const { selector } = JSON.parse(String(init!.body));
      const hit = selector.startsWith('opening');
      return json(200, { total: hit ? 1 : 0, sessions: hit ? [{ session_id: 'atlas', session_instance: 'i-atlas', title: 'Opening hours', names: [], archived: false, last_activity: '2024-05-01T10:00:00+00:00' }] : [] });
    }
    if (pathname === '/skills') return json(200, { skills: { weather: skill('weather'), 'tidy notes': skill('tidy notes') } });
    if (pathname === '/api/workshop/boards') return json(200, { ok: true, boards: Object.values(boards), style_presets: [] });
    if (pathname.endsWith('/tasks')) return json(200, { ok: true, tasks: [] });
    const asked = /^\/api\/workshop\/boards\/([^/]+)$/.exec(pathname)?.[1];
    if (asked) return boards[asked] ? json(200, { ok: true, board: boards[asked] }) : json(404, { ok: false, error: 'board_not_found' });
    const id = /^\/sessions\/([^/]+)\/view$/.exec(pathname)?.[1];
    return id ? json(200, view(id)) : json(200, {});
  }));
});
afterEach(() => { cleanup(); resetPolling(); vi.unstubAllGlobals(); });

const address = () => location.pathname + location.search + location.hash;
const start = async (path: string) => {
  history.replaceState(null, '', path);
  render(<App />);
  await waitFor(() => expect(document.querySelector('[data-frame="masthead"]')).not.toBeNull());
};
/** Ctrl K, the words, and Enter once the row is the first one. */
async function find(words: string, row: string) {
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  fireEvent.change(await screen.findByRole('combobox', { name: /^Search pages/ }), { target: { value: words } });
  await waitFor(() => expect(document.querySelector('[data-command]')?.getAttribute('data-command')).toBe(row));
  fireEvent.keyDown(screen.getByRole('combobox', { name: /^Search pages/ }), { key: 'Enter' });
}
const shownBoard = () => (document.querySelector('#n-ws-board-select') as HTMLSelectElement | null)?.value;
const boardShown = (id: string) => waitFor(() => expect(shownBoard()).toBe(id));

it('opens an old session at its own address, without changing the one the hub uses', async () => {
  await start('/v2/work');
  await find('opening hours', 'session:atlas');
  await screen.findByText('The museum opens at nine');
  expect(address()).toBe('/v2/chat?session=atlas&instance=i-atlas');
  expect(calls).not.toContain('POST /sessions/resume');
});

it('keeps a chat that holds unsent text, and says why the other one did not open', async () => {
  await start('/v2/chat');
  await screen.findByText('Last answer');
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Unsent' } });
  await find('opening hours', 'session:atlas');
  await screen.findByText(/was not opened, because this window has unsent text/);
  expect((document.querySelector('[data-composer]') as HTMLTextAreaElement).value).toBe('Unsent');
  expect(screen.queryByText('The museum opens at nine')).toBeNull();
});

it('opens a project on its own board, from another page and from Workshop, and again after another was chosen', async () => {
  await start('/v2/work');
  await find('museum', 'project:b2');
  await boardShown('b2');
  expect(address()).toBe('/v2/workshop#workshop-board=b2');
  await find('garden shed', 'project:b1');
  await boardShown('b1');
  fireEvent.change(document.querySelector('#n-ws-board-select')!, { target: { value: 'b2' } });
  await boardShown('b2');
  expect(address()).toBe('/v2/workshop');
  await find('garden shed', 'project:b1');
  await boardShown('b1');
});

it('keeps a board with text that is not saved, and says when a board is gone', async () => {
  await start('/v2/workshop#workshop-board=b1');
  await boardShown('b1');
  fireEvent.click(screen.getByRole('button', { name: 'New board' }));
  fireEvent.change(screen.getByLabelText(/^Board title/), { target: { value: 'Half a title' } });
  await find('museum', 'project:b2');
  await screen.findByText(/The other board was not opened, because you have unsaved text here/);
  expect(shownBoard()).toBe('b1');
  expect((screen.getByLabelText(/^Board title/) as HTMLInputElement).value).toBe('Half a title');
  fireEvent.change(screen.getByLabelText(/^Board title/), { target: { value: '' } });
  delete boards.b2;
  act(() => { history.pushState(null, '', '/v2/workshop#workshop-board=b2'); window.dispatchEvent(new PopStateEvent('popstate')); });
  await screen.findByText(/The requested board no longer exists/);
  expect(shownBoard()).toBeUndefined();
});

it('opens a skill on the Skills page, another one from there, and leaves its name behind on other pages', async () => {
  await start('/v2/work');
  await find('tidy', 'skill:tidy notes');
  await screen.findByRole('button', { name: 'close tidy notes' });
  expect(address()).toBe('/v2/console/skills#skill=tidy%20notes');
  expect(screen.queryByRole('button', { name: 'open weather' })).toBeNull();
  await find('weather', 'skill:weather');
  await screen.findByRole('button', { name: 'close weather' });
  fireEvent.click(screen.getByRole('button', { name: 'close weather' }));
  expect(address()).toBe('/v2/console/skills');
  await find('weather', 'skill:weather');
  await screen.findByRole('button', { name: 'close weather' });
  fireEvent.click(document.querySelector('[data-frame="masthead"] a[data-area="work"]')!);
  await waitFor(() => expect(address()).toBe('/v2/work'));
});
