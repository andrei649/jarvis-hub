/** H140: a question with images is kept, stopped and drawn again like any other. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { claimChat } from '../chat-ownership';
import { withLiveReplies } from '../live-replies';
import { composerSend } from '../home/talk/test-support';
import { installWindows } from './chat-windows-support';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const SID = 'chat-1', INSTANCE = 'instance-1', TURN = 'a'.repeat(32), ROUTE = '/api/vlm/composer/selected-chat';
const KEPT = { 'X-Nerva-Reconnect': '1', 'X-Nerva-Hub-Run': 'run-1', 'X-Nerva-Reconnect-Window': '1800' };
const IMAGE = { model: 'vision-model', backend: 'ollama', destination: 'http://127.0.0.1:11434', local: true };
const END = { type: 'end', text: 'A blue square.', image: IMAGE, notices: [], session_id: SID, session_instance: INSTANCE };

beforeEach(() => {
  cleanup(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1'); sessionStorage.setItem('nerva.chat.session_id', SID);
  URL.createObjectURL = vi.fn(() => 'blob:image'); URL.revokeObjectURL = vi.fn();
  history.replaceState(null, '', '/v2/chat');
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function imageHub() {
  const hub = {
    requests: [] as Array<{ path: string; body: any; headers: Headers }>,
    turns: [] as any[], live: [] as any[],
    frames: null as ReadableStreamDefaultController<Uint8Array> | null,
    send: (id: number, event: unknown) => hub.frames!.enqueue(new TextEncoder().encode(`id: ${id}\ndata: ${JSON.stringify(event)}\n\n`)),
    paths: (path: string) => hub.requests.filter(request => request.path === path),
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = String(url).split('?')[0];
    hub.requests.push({ path, body: init.body ? JSON.parse(String(init.body)) : undefined, headers: new Headers(init.headers) });
    if (path === `/sessions/${SID}/view`) return Response.json({ session: SID, session_instance: INSTANCE, turns: hub.turns });
    if (path === '/chat/stream/live') return Response.json({ turns: hub.live, run: 'run-1' });
    if (path === '/chat/interrupt') return Response.json({ ok: true, interrupted: 1 });
    if (path.endsWith('/selected-prepare')) return Response.json({ configured: true, review_token: 'review-token-'.repeat(4),
      session_id: SID, ...IMAGE });
    if ([ROUTE, '/chat/stream/attach', '/chat/stream/resume'].includes(path))
      return new Response(new ReadableStream({ start: controller => { hub.frames = controller; } }), { headers: KEPT });
    return Response.json({ configured: false, revision: '0', preferences: {} });
  }));
  return hub;
}
const field = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
async function askAboutImage(hub: ReturnType<typeof imageHub>) {
  render(<App />);
  await waitFor(() => expect(hub.paths('/chat/stream/live')).not.toHaveLength(0));
  fireEvent.change(await screen.findByLabelText('Attach images'), { target: { files: [new File(['image'], 'shot.png', { type: 'image/png' })] } });
  fireEvent.change(field(), { target: { value: 'What is this?' } });
  await waitFor(() => expect(hub.paths('/api/vlm/composer/selected-prepare')).not.toHaveLength(0));
  await waitFor(() => expect(composerSend().hasAttribute('disabled')).toBe(false));
  fireEvent.click(composerSend());
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(1, { type: 'start', agent: 'jarvis' });
}
const kept = (over: object = {}) => ({ turn_id: TURN, question: 'What is this?', agent: 'jarvis', session_instance: INSTANCE,
  asked_at: Date.parse('2026-01-02T10:00:00Z') / 1000, began_at: Date.parse('2026-01-02T10:00:00Z') / 1000,
  saves: true, done: false, attached: false, kept_seconds: 1800, ...over });

it('an image question is sent once and goes on from where a lost connection left it', async () => {
  const hub = imageHub();
  await askAboutImage(hub);
  const [sent] = hub.paths(ROUTE);
  expect(sent.headers.get('X-Nerva-Reconnect')).toMatch(/^[a-f0-9]{64}$/);
  const first = hub.frames!;
  hub.frames = null;
  await act(async () => { first.error(new Error('lost')); });
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(2, END);
  await screen.findByText('A blue square.');
  expect(screen.getByText(/vision-model/)).toBeTruthy();   // drawn as an image answer, with its model
  expect(hub.paths('/chat/stream/resume')[0].headers.get('Last-Event-ID')).toBe('1');
  expect(hub.paths(ROUTE)).toHaveLength(1);
}, 20_000);

it.each([[true, 'saved in the chat'], [false, 'not saved in the chat']])('a reloaded page draws the image answer (saves: %s)', async saves => {
  const hub = imageHub();
  hub.live = [kept({ saves, began_at: saves ? kept().began_at : null })];
  // The same words were asked before: that saved question is not the one being answered.
  hub.turns = [{ role: 'user', content: 'What is this?', timestamp: '2026-01-02T10:00:01+00:00' }];
  render(<App />);
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(2, { type: 'replay', shortened: false, events: [{ type: 'start', agent: 'jarvis' }] });
  hub.send(3, END);
  await screen.findByText('A blue square.');
  expect(screen.getAllByText('What is this?')).toHaveLength(saves ? 1 : 2);
  expect(hub.paths(ROUTE)).toHaveLength(0);
}, 20_000);

it('a failed image question says why, also to the page that comes back', async () => {
  const hub = imageHub();
  hub.live = [kept({ saves: false, done: true })];
  render(<App />);
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(2, { type: 'replay', shortened: false, events: [{ ...END, text: '', image: { error: 'Vision analysis failed' } }] });
  await screen.findByText(/^Vision analysis failed: /);
}, 20_000);

it('nothing else is sent beside an image question, and Stop reaches the hub', async () => {
  const hub = imageHub();
  await askAboutImage(hub);
  fireEvent.change(field(), { target: { value: 'Another one' } });
  fireEvent.keyDown(field(), { key: 'Enter' });
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Steer' })); });
  expect(field().value).toBe('Another one');
  expect([hub.paths('/chat/stream'), hub.paths('/chat/steer')]).toEqual([[], []]);
  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  await waitFor(() => expect(hub.paths('/chat/interrupt')).toHaveLength(1));
  expect(hub.paths('/chat/interrupt')[0].body).toEqual({ turn_id: hub.paths(ROUTE)[0].headers.get('X-Nerva-Turn-Id'), hold: true });
  hub.send(2, { ...END, text: 'Stopped.', image: undefined, notices: [{ code: 'turn_interrupted', text: 'Interrupted' }] });
  await screen.findByText('Stopped.');
  // The composer is free again.
  await waitFor(() => expect(composerSend().hasAttribute('disabled')).toBe(false));
}, 20_000);

it('an image question moves to another window like any other, without stopping', async () => {
  const windows = installWindows();
  try {
    const hub = imageHub();
    await askAboutImage(hub);
    const popped = claimChat({ principal: JSON.stringify(['', '', '']), session: SID, instance: INSTANCE, popout: true },
      { onState: () => {}, yields: () => false, canMove: () => true, release: () => {}, draft: () => '', draftMoved: () => {}, onDraft: () => {}, onChanged: () => {} });
    expect(await popped.ready).toBe('owner');
    await screen.findByText(/continues in the other window/);
    expect(hub.requests.filter(request => /discard|interrupt/.test(request.path))).toEqual([]);
    popped.stop();
  } finally { cleanup(); windows.remove(); }
}, 20_000);

it('a lost image question that the hub saved is read from the conversation', async () => {
  const hub = imageHub();
  await askAboutImage(hub);
  hub.turns = [{ role: 'user', content: 'What is this?\n[1 image attached]', timestamp: new Date().toISOString() },
    { role: 'assistant', agent_id: 'jarvis', content: 'A saved answer.', timestamp: new Date().toISOString() }];
  const fetched = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => String(url) === '/chat/stream/resume'
    ? Response.json({ error: 'stream_unavailable', run: 'run-2' }, { status: 404 }) : fetched(url, init)));
  await act(async () => { hub.frames!.error(new Error('lost')); });
  await screen.findByText('A saved answer.');
}, 20_000);

it('a saved image question is recognised by its words, not by those of another question', () => {
  const at = '2026-01-02T10:00:02.000Z';
  const reply = { turnId: TURN, question: 'What', agent: 'jarvis', instance: INSTANCE, askedAt: Date.parse(at) - 1000, beganAt: null,
    done: false, attached: false, saves: true, kept: 1800, admin: false };
  const row = (content: string) => ({ role: 'user', content, timestamp: at });
  expect(withLiveReplies([row('What\n[2 images attached]')], [reply]).replies[0].row).toBeTruthy();
  expect(withLiveReplies([row('What\n[1 image attached]\n[1 previous image referenced]')], [reply]).replies[0].row).toBeTruthy();
  expect(withLiveReplies([row('What is this?')], [reply]).replies[0].row).toBeUndefined();
});
