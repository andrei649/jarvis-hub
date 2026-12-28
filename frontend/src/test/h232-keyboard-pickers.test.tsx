/* H232: the keyboard alone chooses the conversation, the model and the skill of the next message, in
   the whole App: Ctrl K, a word, Enter, the arrow keys, Enter. A model and a skill begin the message
   box; nothing is sent before the owner sends it. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../app';
import { RECENT_KEY } from '../nav/commands';
import { resetPolling } from '../signals/poll';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {}, status: 'idle' }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../gap', () => ({ FirstRunGate: () => null, ProjectsMode: () => null, ConsolePanel: ({ panelId }: { panelId: string }) => <div>Panel {panelId}</div> }));

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const said: Record<string, string> = { last: 'Last answer', atlas: 'The museum opens at nine' };
const view = (id: string) => ({ session: id, session_instance: `i-${id}`, turns: [{ role: 'assistant', content: said[id] }] });
const MODELS = {
  local: [{ provider: 'lm-studio', model: 'qwen-7b', about: null }, { provider: 'ollama', model: 'qwen-7b', about: null }, { provider: 'ollama', model: 'two words', about: null }],
  cloud: [{ provider: 'anthropic', name: 'Anthropic', problem: '', models: [{ model: 'claude-x', about: { input_usd: 3, output_usd: 15 } }] },
    { provider: 'gemini', name: 'Gemini', problem: 'cloud use is off', models: [{ model: 'gemini-x', about: null }] }],
  committees: [{ provider: 'moa', model: 'panel', about: '', local: true, members: ['a', 'b'], problem: '' }],
};
const skill = (name: string) => ({ kind: 'skill', name, command: `/${name}`, description: 'Skill', tier: 'admin', usage: '[instruction]' });
const COMMANDS = { ok: true, commands: [], truncated: false, shortcuts_unavailable: false,
  shortcuts: [skill('tidy-desk'), skill('weather'), { kind: 'quick', name: 'standup', command: '/standup', description: '', tier: 'admin', usage: '' }] };
let calls: string[];
let hub: Record<string, () => Response | Promise<Response>>;

beforeEach(() => {
  cleanup(); resetPolling(); localStorage.clear(); sessionStorage.clear(); localStorage.setItem('hud.seen', '1');
  calls = [];
  hub = { '/api/chat/models': () => json(200, MODELS), '/api/commands': () => json(200, COMMANDS) };
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const { pathname, search } = new URL(String(input), 'http://hub.test');
    calls.push(`${init?.method || 'GET'} ${pathname}${pathname === '/api/commands' ? search : ''}`);
    if (hub[pathname]) return hub[pathname]();
    if (pathname === '/memory') return json(200, view('last'));
    if (pathname === '/sessions/page') return json(200, { sessions: [{ id: 'last', instance_id: 'i-last', title: 'Groceries' }, { id: 'atlas', instance_id: 'i-atlas', title: 'Opening hours' }], next_cursor: null });
    if (pathname === '/sessions/resolve') return json(200, { total: 0, sessions: [] });
    const id = /^\/sessions\/([^/]+)\/view$/.exec(pathname)?.[1];
    return id ? json(200, view(id)) : json(200, {});
  }));
});
afterEach(() => { cleanup(); resetPolling(); vi.unstubAllGlobals(); });

const box = () => document.querySelector('[data-composer]') as HTMLTextAreaElement;
const field = () => screen.getByRole('combobox', { name: /^Search pages/ });
const key = (name: string) => fireEvent.keyDown(document.activeElement!, { key: name });
const rows = () => [...document.querySelectorAll('[data-command]')].map((row) => row.getAttribute('data-command'));
const sheet = () => document.querySelector('[data-cmd="sheet"]')?.textContent ?? '';
const turns = () => calls.filter((call) => /^POST \/chat/.test(call));
async function start(path = '/v2/chat') {
  history.replaceState(null, '', path);
  render(<App />);
  await waitFor(() => expect(document.querySelector('[data-frame="masthead"]')).not.toBeNull());
  if (path === '/v2/chat') await screen.findByText('Last answer');
}
/** Ctrl K, "choose a <word>", Enter: from here every key goes to what has the focus. */
async function picker(word: string) {
  fireEvent.keyDown(document.activeElement!, { key: 'k', ctrlKey: true });
  await waitFor(() => expect(document.activeElement).toBe(field()));
  fireEvent.change(field(), { target: { value: `choose a ${word}` } });
  key('Enter');
  await waitFor(() => expect(document.querySelector('[data-cmd="scope"]')).not.toBeNull());
  expect(document.activeElement).toBe(field());
}

describe('with the keyboard only', () => {
  it('chooses a model for this conversation', async () => {
    await start();
    box().focus();
    await picker('model');
    await waitFor(() => expect(rows()).toEqual(['model:lm-studio:qwen-7b', 'model:ollama:qwen-7b', 'model:anthropic:claude-x', 'model:moa:panel']));
    expect(sheet()).toContain('Gemini: cloud use is off.');
    expect(sheet()).toContain('Anthropic · the message leaves this machine · $3 in, $15 out per million tokens');
    key('ArrowDown'); key('Enter');
    await waitFor(() => expect(box().value).toBe('/model ollama:qwen-7b'));
    await waitFor(() => expect(document.activeElement).toBe(box()));
    expect(turns()).toEqual([]);
    key('Enter');
    await waitFor(() => expect(turns()).toHaveLength(1));
    expect(localStorage.getItem(RECENT_KEY)).not.toContain('qwen');
  });

  it('chooses a skill, before the words that are already typed', async () => {
    await start();
    box().focus();
    fireEvent.change(box(), { target: { value: 'the top drawer' } });
    await picker('skill');
    await waitFor(() => expect(rows()).toEqual(['use:/tidy-desk', 'use:/weather']));
    expect(calls).toContain('GET /api/commands?agent=jarvis');
    fireEvent.change(field(), { target: { value: 'tid' } });
    await waitFor(() => expect(rows()).toEqual(['use:/tidy-desk']));
    key('Enter');
    await waitFor(() => expect(box().value).toBe('/tidy-desk the top drawer'));
    await waitFor(() => expect(document.activeElement).toBe(box()));
    expect(turns()).toEqual([]);
  });

  it('chooses a conversation', async () => {
    await start();
    await picker('conversation');
    await waitFor(() => expect(rows()).toEqual(['session:last', 'session:atlas']));
    key('ArrowDown'); key('Enter');
    await screen.findByText('The museum opens at nine');
    expect(location.search).toBe('?session=atlas&instance=i-atlas');
  });

  it('brings a model from a page without a message box to one that has it', async () => {
    await start('/v2/console/logs');
    await picker('model');
    await waitFor(() => expect(rows()).toHaveLength(4));
    key('Enter');
    await waitFor(() => expect(box()?.value).toBe('/model lm-studio:qwen-7b'));
    await waitFor(() => expect(document.activeElement).toBe(box()));
  });

  it('gives the focus back on Esc, and Backspace searches everything again', async () => {
    await start();
    box().focus();
    await picker('model');
    key('Escape');
    expect(document.querySelector('[data-cmd="sheet"]')).toBeNull();
    expect(document.activeElement).toBe(box());
    await picker('skill');
    key('Backspace');
    await waitFor(() => expect(rows()).toContain('area:work'));
  });
});

it('keeps a draft, and says why the model was not put there', async () => {
  await start();
  fireEvent.change(box(), { target: { value: 'half a sentence' } });
  await picker('model');
  await waitFor(() => expect(rows()).toHaveLength(4));
  key('Enter');
  await screen.findByText(/already holds a draft/);
  expect(box().value).toBe('half a sentence');
});

it('says why there is nothing to choose', async () => {
  let answer: () => void = () => {};
  hub['/api/chat/models'] = () => new Promise((done) => { answer = () => done(json(403, {})); });
  hub['/api/commands'] = () => json(503, { ok: false });
  await start();
  await picker('model');
  expect(sheet()).toContain('Reading the list…');
  await act(async () => { answer(); });
  await waitFor(() => expect(sheet()).toContain('Sign in as the owner to choose from this list.'));
  key('Enter');                                              // nothing to run
  expect(document.querySelector('[data-cmd="sheet"]')).not.toBeNull();
  key('Escape');
  await picker('skill');
  await waitFor(() => expect(sheet()).toContain('The hub did not answer.'));
});
