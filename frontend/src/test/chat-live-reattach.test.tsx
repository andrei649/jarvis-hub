/** H140 and H180 in the page people use: the App, its composer, and a hub that keeps replies. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { claimChat } from '../chat-ownership';
import { composerSend } from '../home/talk/test-support';
import { withLiveReplies } from '../live-replies';
import { installWindows } from './chat-windows-support';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

const SID = 'chat-1', INSTANCE = 'instance-1', TURN = 'a'.repeat(32);
const KEPT = { 'X-Nerva-Reconnect': '1', 'X-Nerva-Hub-Run': 'run-1', 'X-Nerva-Reconnect-Window': '1800' };
let windows: ReturnType<typeof installWindows> | null = null;

beforeEach(() => {
  cleanup(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1'); sessionStorage.setItem('nerva.chat.session_id', SID);
  history.replaceState(null, '', '/v2/chat');
});
afterEach(() => { cleanup(); windows?.remove(); windows = null; vi.restoreAllMocks(); vi.unstubAllGlobals(); });

/** One hub with one kept reply: what the relay in agents/core/chat_reconnect.py answers. */
function fakeHub() {
  const hub = {
    requests: [] as Array<{ path: string; body: any; headers: Headers }>,
    turns: [{ role: 'user', content: 'Long question', timestamp: '2026-01-02T10:00:01+00:00' }] as any[],
    live: [{ turn_id: TURN, question: 'Long question', agent: 'jarvis', session_instance: INSTANCE,
      asked_at: Date.parse('2026-01-02T10:00:00Z') / 1000, began_at: Date.parse('2026-01-02T10:00:00Z') / 1000,
      done: false, attached: false, kept_seconds: 1800 }] as any[],
    frames: null as ReadableStreamDefaultController<Uint8Array> | null,
    streams: [] as ReadableStreamDefaultController<Uint8Array>[],
    on: (index: number, id: number, event: unknown) => hub.streams[index].enqueue(new TextEncoder().encode(`id: ${id}\ndata: ${JSON.stringify(event)}\n\n`)),
    send: (id: number, event: unknown) => hub.frames!.enqueue(new TextEncoder().encode(`id: ${id}\ndata: ${JSON.stringify(event)}\n\n`)),
    paths: (path: string) => hub.requests.filter(request => request.path === path),
    attach: () => new Response(new ReadableStream({ start: controller => { hub.frames = controller; hub.streams.push(controller); } }), { headers: KEPT }),
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const path = String(url).split('?')[0];
    hub.requests.push({ path, body: init.body ? JSON.parse(String(init.body)) : undefined, headers: new Headers(init.headers) });
    if (path === `/sessions/${SID}/view`) return Response.json({ session: SID, session_instance: INSTANCE, turns: hub.turns });
    if (path === '/chat/stream/live') return Response.json({ turns: hub.live, run: 'run-1' });
    if (path === '/chat/stream/attach' || path === '/chat/stream') return hub.attach();
    return Response.json({ ok: true });
  }));
  return hub;
}

const field = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
const otherWindow = (states: string[], options: { popout?: boolean; hadIt?: boolean; released?: () => void; draft?: string; onDraft?: (text: string) => void } = {}) =>
  claimChat({ principal: JSON.stringify(['', '', '']), session: SID, instance: INSTANCE, popout: options.popout ?? false, hadIt: options.hadIt },
    { onState: state => { states.push(state); }, yields: () => false, canMove: () => true, release: options.released ?? (() => {}),
      draft: () => options.draft ?? '', draftMoved: () => {}, onDraft: options.onDraft ?? (() => {}), onChanged: () => {} });

it('a reloaded page draws the reply from its first word and sends nothing again', async () => {
  const hub = fakeHub();
  render(<App />);
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(3, { type: 'replay', shortened: false, events: [{ type: 'start', agent: 'jarvis' }, { type: 'token', text: 'First words, ' }] });
  await screen.findByText(/First words,/);
  hub.send(4, { type: 'token', text: 'last words.' });
  hub.send(5, { type: 'end', text: 'First words, last words.', session_id: SID, session_instance: INSTANCE });
  await screen.findByText('First words, last words.');
  expect(screen.getAllByText('Long question')).toHaveLength(1);
  expect(hub.paths('/chat/stream')).toHaveLength(0);
  const [attach] = hub.paths('/chat/stream/attach');
  expect(attach.body).toEqual({ session_id: SID, expected_session_instance: INSTANCE });
  expect(attach.headers.get('X-Nerva-Turn-Id')).toBe(TURN);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(attach.headers.get('X-Nerva-Reconnect'));
});

it('a finished and saved reply is read from history, one that was not saved is still replayed', () => {
  const reply = { turnId: TURN, question: 'q', agent: 'jarvis', instance: INSTANCE, askedAt: 900, beganAt: 1000, done: true, attached: false, saves: true, kept: 1800, admin: false };
  const at = (ms: number) => new Date(ms).toISOString();
  const older = [{ role: 'user', content: 'q', timestamp: at(10) }, { role: 'assistant', content: 'old', timestamp: at(20) }];
  const asked = { role: 'user', content: 'q', timestamp: at(1500) };
  const answered = { role: 'assistant', content: 'a', timestamp: at(1600) };
  expect(withLiveReplies([...older, asked, answered], [reply])).toEqual({ rows: [...older, asked, answered], replies: [] });
  expect(withLiveReplies([...older, asked], [reply])).toEqual({ rows: older, replies: [{ reply, row: asked }] });
  // Still running: what is saved of it so far is not drawn beside the live reply.
  expect(withLiveReplies([...older, asked, answered], [{ ...reply, done: false }]).rows).toEqual(older);
  const waiting = { ...reply, beganAt: null, done: false };
  expect(withLiveReplies(older, [waiting])).toEqual({ rows: older, replies: [{ reply: waiting }] });
  // It waited when it was listed and had begun when the saved rows were read.
  expect(withLiveReplies([...older, asked], [waiting])).toEqual({ rows: older, replies: [{ reply: waiting, row: asked }] });
});

it('Reconnect now asks at once, and the option stays off for a browser that turned it off', async () => {
  const hub = fakeHub();
  hub.live = []; hub.turns = [];
  render(<App />);
  await waitFor(() => expect(hub.paths('/chat/stream/live')).not.toHaveLength(0));
  fireEvent.change(field(), { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(hub.frames).toBeTruthy());
  let down = true;
  const fetched = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (String(url) !== '/chat/stream/resume') return fetched(url, init);
    hub.requests.push({ path: '/chat/stream/resume', body: undefined, headers: new Headers(init.headers) });
    if (down) throw new TypeError('offline');
    return hub.attach();
  }));
  hub.send(1, { type: 'start' });
  hub.send(2, { type: 'token', text: 'Half ' });
  await screen.findByText(/Half/);
  await act(async () => { hub.frames!.error(new Error('lost')); });
  const now = await screen.findByRole('button', { name: 'Reconnect now' });
  // Let the wait between tries grow past the test's own patience.
  await waitFor(() => expect(hub.paths('/chat/stream/resume').length).toBeGreaterThan(2), { timeout: 4000 });
  down = false;
  hub.frames = null;
  const tries = hub.paths('/chat/stream/resume').length;
  fireEvent.click(now);
  await waitFor(() => expect(hub.paths('/chat/stream/resume')).toHaveLength(tries + 1), { timeout: 300 });
  await waitFor(() => expect(hub.frames).toBeTruthy());
  expect(hub.paths('/chat/stream/resume').pop()!.headers.get('Last-Event-ID')).toBe('2');
  hub.send(3, { type: 'end', text: 'Half and the rest', session_id: SID, session_instance: INSTANCE });
  await screen.findByText('Half and the rest');
  expect(screen.queryByRole('button', { name: 'Reconnect now' })).toBeNull();
});

it('a reply the hub finished after this page lost it is read from the saved conversation', async () => {
  const hub = fakeHub();
  hub.live = []; hub.turns = [];
  render(<App />);
  await waitFor(() => expect(hub.paths('/chat/stream/live')).not.toHaveLength(0));
  fireEvent.change(field(), { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(hub.frames).toBeTruthy());
  const fetched = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => String(url) === '/chat/stream/resume'
    ? Response.json({ error: 'stream_unavailable', run: 'run-2' }, { status: 404 }) : fetched(url, init)));
  hub.send(1, { type: 'token', text: 'Half ' });
  await screen.findByText(/Half/);
  await act(async () => { hub.frames!.error(new Error('lost')); });
  await screen.findByText(/Nerva restarted while this reply was being written/);
  cleanup();
  // The same loss once the hub has the whole reply saved.
  hub.frames = null;
  render(<App />);
  await waitFor(() => expect(hub.paths('/chat/stream/live').length).toBeGreaterThan(1));
  fireEvent.change(field(), { target: { value: 'Question' } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.turns = [{ role: 'user', content: 'Question', timestamp: new Date().toISOString() },
    { role: 'assistant', agent_id: 'jarvis', content: 'The whole reply', timestamp: new Date().toISOString() }];
  await act(async () => { hub.frames!.error(new Error('lost')); });
  await screen.findByText('The whole reply');
});

it('a chat owned by another window cannot send, steer or stop, and comes back with its reply', async () => {
  windows = installWindows();
  const hub = fakeHub();
  const states: string[] = [];
  const popped = otherWindow(states, { popout: true, draft: 'typed over there' });
  await popped.ready;
  render(<App />);
  await screen.findByText(/open in another window/);
  await screen.findByText('Long question');
  fireEvent.change(field(), { target: { value: 'Do not send me' } });
  expect(composerSend().hasAttribute('disabled')).toBe(true);
  fireEvent.keyDown(field(), { key: 'Enter' });
  expect(field().value).toBe('Do not send me');
  expect([hub.paths('/chat/stream'), hub.paths('/chat/stream/attach'), hub.paths('/chat/stream/live')]).toEqual([[], [], []]);
  // Leaving for a new chat needs nothing from the window that writes in this one.
  fireEvent.change(field(), { target: { value: '/new' } });
  expect(composerSend().hasAttribute('disabled')).toBe(false);
  fireEvent.change(field(), { target: { value: 'Do not send me' } });
  fireEvent.click(screen.getByRole('button', { name: 'Continue here' }));
  await waitFor(() => expect(states[states.length - 1]).toBe('peer'));
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(1, { type: 'replay', shortened: false, events: [{ type: 'token', text: 'Whole ' }] });
  hub.send(2, { type: 'end', text: 'Whole reply', session_id: SID, session_instance: INSTANCE });
  await screen.findByText('Whole reply');
  expect(hub.paths('/chat/stream')).toHaveLength(0);
  expect(hub.paths('/chat/stream/attach')).toHaveLength(1);
  expect(field().value).toBe('Do not send me\ntyped over there');
  popped.stop();
});

it('reloading the separate window takes its text back out of this composer', async () => {
  windows = installWindows();
  fakeHub().live = [];
  const popped = otherWindow([], { popout: true, draft: 'typed over there' });
  await popped.ready;
  render(<App />);
  await screen.findByText(/open in another window/);
  fireEvent.change(field(), { target: { value: 'mine' } });
  window.dispatchEvent(new Event('pagehide'));
  popped.stop();
  await waitFor(() => expect(field().value).toBe('mine\ntyped over there'));
  const back: string[] = [];
  const reloaded = otherWindow([], { popout: true, hadIt: true, onDraft: text => back.push(text) });
  await waitFor(() => expect(back).toEqual(['typed over there']));
  await waitFor(() => expect(field().value).toBe('mine'));
  reloaded.stop();
});

it('text that arrives while the chat is not on screen waits for the message box', async () => {
  windows = installWindows();
  const hub = fakeHub();
  hub.live = [];
  const popped = otherWindow([], { popout: true, draft: 'typed over there' });
  await popped.ready;
  history.replaceState(null, '', '/v2/work');
  render(<App />);
  await waitFor(() => expect(hub.paths(`/sessions/${SID}/view`)).not.toHaveLength(0));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 50)); });   // it waits for the other window
  expect(field()).toBeNull();
  window.dispatchEvent(new Event('pagehide'));
  popped.stop();
  await waitFor(() => expect(sessionStorage.getItem('nerva.chat.owner')).toBe(SID));
  await act(async () => { window.dispatchEvent(new Event('nerva-desktop-handoff')); });
  await waitFor(() => expect(field()?.value).toBe('typed over there'));
});

it('popping a chat out hands its running reply over without stopping it, and closing it restores the reply here', async () => {
  windows = installWindows();
  const hub = fakeHub();
  render(<App />);
  await waitFor(() => expect(hub.frames).toBeTruthy());
  hub.send(1, { type: 'replay', shortened: false, events: [{ type: 'token', text: 'Begun ' }] });
  await screen.findByText(/Begun/);
  hub.frames = null;
  const popped = otherWindow([], { popout: true });
  expect(await popped.ready).toBe('owner');
  await screen.findByText(/open in another window/);
  await screen.findByText(/continues in the other window/);
  // Neither a stop nor a discard reached the hub: the reply belongs to the other window now.
  expect(hub.requests.filter(request => /discard|interrupt/.test(request.path))).toEqual([]);
  popped.stop();
  await waitFor(() => expect(hub.paths('/chat/stream/attach')).toHaveLength(2));
  hub.send(1, { type: 'replay', shortened: false, events: [{ type: 'token', text: 'Begun and ' }] });
  hub.send(2, { type: 'end', text: 'Begun and done', session_id: SID, session_instance: INSTANCE });
  await screen.findByText('Begun and done');
  expect(screen.queryByText(/open in another window/)).toBeNull();
  expect(screen.getAllByText('Long question')).toHaveLength(1);
  expect(hub.paths('/chat/stream')).toHaveLength(0);
});

it('a reply another device is reading is offered here, not taken', async () => {
  const hub = fakeHub();
  hub.live[0].attached = true;
  render(<App />);
  const offer = await screen.findByRole('button', { name: 'Continue here' }, { timeout: 8000 });
  expect(hub.paths('/chat/stream/attach')).toHaveLength(0);
  fireEvent.click(offer);
  await waitFor(() => expect(hub.paths('/chat/stream/attach')).toHaveLength(1));
  expect(hub.paths('/chat/stream/attach')[0].body.take).toBe(true);
}, 12000);

const ended = (text: string) => ({ type: 'end', text, session_id: SID, session_instance: INSTANCE });
async function ask(hub: ReturnType<typeof fakeHub>, text: string) {
  const before = hub.streams.length;
  fireEvent.change(field(), { target: { value: text } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(hub.streams).toHaveLength(before + 1));
}
async function opened(hub: ReturnType<typeof fakeHub>) {
  hub.live = []; hub.turns = [];
  render(<App />);
  await waitFor(() => expect(hub.paths('/chat/stream/live')).not.toHaveLength(0));
}

it.each([['this conversation', SID], ['a conversation the first reply names', null]])(
  'the end of one reply leaves the other in flight alone in %s', async (_name, session) => {
    if (!session) sessionStorage.removeItem('nerva.chat.session_id');
    const hub = fakeHub();
    hub.live = []; hub.turns = [];
    render(<App />);
    await waitFor(() => expect(hub.paths(session ? '/chat/stream/live' : '/memory')).not.toHaveLength(0));
    await ask(hub, 'First question');
    await ask(hub, 'Second question');
    await act(async () => { hub.on(0, 1, { type: 'token', text: 'One' }); hub.on(0, 2, ended('First reply')); });
    await screen.findByText('First reply');
    await act(async () => { hub.on(1, 1, { type: 'start', agent: 'jarvis' }); hub.on(1, 2, { type: 'token', text: 'Two' }); });
    await screen.findByText('Two');
    await act(async () => { hub.on(1, 3, ended('Second reply')); });
    await screen.findByText('Second reply');
    expect(screen.queryByText(/may be incomplete/)).toBeNull();
    expect(hub.paths('/chat/stream')).toHaveLength(2);
  });

it('two replies picked up after a reload are both drawn to their end', async () => {
  const hub = fakeHub();
  hub.live.push({ ...hub.live[0], turn_id: 'b'.repeat(32), question: 'Queued question', began_at: null, asked_at: hub.live[0].asked_at + 2 });
  render(<App />);
  await screen.findByText('Queued question');
  await waitFor(() => expect(hub.streams).toHaveLength(1));
  await act(async () => { hub.on(0, 1, { type: 'replay', events: [{ type: 'token', text: 'Long' }] }); });
  await screen.findByText('Long');
  // The one that waits holds no connection: a browser has six for one hub.
  expect(hub.streams).toHaveLength(1);
  await act(async () => { hub.on(0, 2, ended('Long reply')); });
  await screen.findByText('Long reply');
  await waitFor(() => expect(hub.streams).toHaveLength(2));
  await act(async () => { hub.on(1, 1, { type: 'replay', events: [] }); hub.on(1, 2, ended('Queued reply')); });
  await screen.findByText('Queued reply');
  expect([screen.getAllByText('Long question'), screen.getAllByText('Queued question')].map(found => found.length)).toEqual([1, 1]);
  expect(screen.queryByText(/may be incomplete/)).toBeNull();
});

it('a lost reply is read from the saved conversation once the next one has ended', async () => {
  const hub = fakeHub();
  await opened(hub);
  await ask(hub, 'First question');
  await ask(hub, 'Second question');
  const fetched = globalThis.fetch as any;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => String(url) === '/chat/stream/resume'
    ? Response.json({ error: 'stream_unavailable', run: 'run-1' }, { status: 404 }) : fetched(url, init)));
  await act(async () => { hub.on(0, 1, { type: 'token', text: 'Half' }); });
  await screen.findByText('Half');
  await act(async () => { hub.streams[0].error(new Error('lost')); });
  await screen.findByText(/no longer available to resume/);
  const now = new Date().toISOString();
  hub.turns = [['user', 'First question'], ['assistant', 'The whole first reply'], ['user', 'Second question'], ['assistant', 'Second reply']]
    .map(([role, content]) => ({ role, content, timestamp: now }));
  await act(async () => { hub.on(1, 1, ended('Second reply')); });
  await screen.findByText('The whole first reply');
  expect(screen.queryByText(/no longer available to resume/)).toBeNull();
});

it.each([['1800', /Reconnecting to the same reply.*for up to 30 min without this page and saves it/], ['0', null]])(
  'promises to keep a reply only once the hub has it (kept for %s seconds)', async (seconds, promise) => {
    const hub = fakeHub();
    await opened(hub);
    const fetched = globalThis.fetch as any;
    let lost = true;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
      if (!String(url).startsWith('/chat/stream')) return fetched(url, init);
      if (lost) throw new TypeError('refused');
      if (String(url) === '/chat/stream/resume') {
        const answer = hub.attach();
        answer.headers.set('X-Nerva-Reconnect-Window', seconds);
        return answer;
      }
      return fetched(url, init);
    }));
    fireEvent.change(field(), { target: { value: 'Did it arrive?' } });
    fireEvent.click(composerSend());
    await screen.findByText(/may not have arrived/);
    expect(document.body.textContent).not.toMatch(/saves it|Reconnecting to the same reply/);
    lost = false;
    fireEvent.click(screen.getByRole('button', { name: 'Reconnect now' }));
    await waitFor(() => expect(hub.streams).toHaveLength(1));
    lost = true;
    await act(async () => { hub.on(0, 1, { type: 'token', text: 'Yes' }); hub.streams[0].error(new Error('lost')); });
    await screen.findByText(promise ?? /may be incomplete/);
    if (!promise) expect(document.body.textContent).not.toMatch(/saves it/);
  });

it('opening another chat leaves the running reply with the hub, and coming back continues it', async () => {
  const hub = fakeHub();
  await opened(hub);
  await ask(hub, 'Long question');
  await act(async () => { hub.on(0, 1, { type: 'token', text: 'Begun' }); });
  await screen.findByText('Begun');
  const select = (sessionId: string, turns: any[]) => act(async () => {
    window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: { sessionId, turns, sessionInstance: sessionId === SID ? INSTANCE : 'other' } }));
  });
  await select('chat-2', [{ role: 'user', content: 'Elsewhere' }]);
  await screen.findByText('Elsewhere');
  expect(hub.requests.filter(request => /discard|interrupt/.test(request.path))).toEqual([]);
  hub.live = [{ turn_id: TURN, question: 'Long question', agent: 'jarvis', session_instance: INSTANCE, asked_at: 1, began_at: null, done: false, attached: false }];
  await select(SID, []);
  await waitFor(() => expect(hub.paths('/chat/stream/attach')).toHaveLength(1));
  await act(async () => { hub.on(1, 1, { type: 'replay', events: [{ type: 'token', text: 'Begun' }] }); hub.on(1, 2, ended('Begun and done')); });
  await screen.findByText('Begun and done');
});

it('a command that moves the chat is picked up after a reload and followed to its new conversation', async () => {
  const hub = fakeHub();
  hub.turns = [{ role: 'user', content: 'Long question' }, { role: 'assistant', content: 'First answer' }];
  hub.live = [{ ...hub.live[0], question: '/retry' }];
  const answer = globalThis.fetch;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => String(url).startsWith('/sessions/moved/view')
    ? Response.json({ session: 'moved', session_instance: 'moved-1', turns: [{ role: 'user', content: 'Long question' }, { role: 'assistant', content: 'Second answer' }] })
    : answer(url, init)));
  render(<App />);
  await waitFor(() => expect(hub.frames).toBeTruthy());
  await screen.findByText('First answer');
  hub.send(2, { type: 'replay', shortened: false, events: [{ type: 'start', agent: 'jarvis' }, { type: 'token', text: 'Second' }] });
  hub.send(3, { type: 'end', text: 'Second answer', session_id: 'moved', session_instance: 'moved-1', outcome: {}, notices: [] });
  await screen.findByText('Second answer');
  expect(screen.queryByText('First answer')).toBeNull();
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('moved');
  expect(hub.paths('/chat/stream')).toHaveLength(0);
});
