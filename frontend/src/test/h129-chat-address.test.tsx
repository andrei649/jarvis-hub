/* H129 — a conversation has an address, like every page: a bookmark of it opens that conversation
   after a refresh and in a browser that never saw it, or says why it cannot. Cinema has one too. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { composerSend } from '../home/talk/test-support';
import { resetPolling } from '../signals/poll';
import { trackPageview } from '../analytics';
import { titleProfile } from '../hud-routing';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {}, status: 'idle' }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../shell', async original => ({ ...await original<object>(), CinemaMesh: ({ onExit }: { onExit: () => void }) => <button onClick={onExit}>Leave cinema</button> }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../gap', () => ({ FirstRunGate: () => null, ConsolePanel: ({ panelId }: { panelId: string }) => <div>Panel {panelId}</div>,
  ProjectsMode: () => null }));

type Chat = { instance: string; said: string };
let chats: Record<string, Chat>;
let current: string;
let sent: any[];
let calls: string[];
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const view = (id: string) => ({ session: id, session_instance: chats[id].instance, turns: [{ role: 'assistant', content: chats[id].said }] });

function hub() {
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://hub.test');
    calls.push(`${init?.method || 'GET'} ${url.pathname}`);
    if (url.pathname === '/memory') return json(200, view(current));
    if (url.pathname === '/chat/stream') {
      const body = JSON.parse(String(init!.body));
      sent.push(body);
      return chats[body.session_id] ? new Response('') : json(404, { error: 'session_not_found' });
    }
    const id = /^\/sessions\/([^/]+)\/view$/.exec(url.pathname)?.[1];
    if (!id) return json(200, {});
    if (!chats[id]) return json(404, { error: 'session_not_found' });
    const expected = url.searchParams.get('expected_session_instance');
    return expected && expected !== chats[id].instance ? json(409, { error: 'session_replaced' }) : json(200, view(id));
  }));
}
/** Opens an address: in this browser again (a refresh), or in one that never saw Nerva. */
async function open(address: string, { fresh = false } = {}) {
  cleanup(); resetPolling();
  if (fresh) { sessionStorage.clear(); localStorage.clear(); localStorage.setItem('hud.seen', '1'); }
  history.replaceState(null, '', address);
  render(<App />);
  await waitFor(() => expect(document.querySelector('[data-composer]')).not.toBeNull());
}
const address = () => location.pathname + location.search;
const choose = (id: string) => act(() => { window.dispatchEvent(new CustomEvent('nerva:session-selected', {
  detail: { sessionId: id, sessionInstance: chats[id].instance, turns: view(id).turns } })); });
const back = () => act(async () => { history.back(); await new Promise(done => setTimeout(done, 20)); });

beforeEach(() => {
  chats = { alpha: { instance: 'a1', said: 'Alpha answer' }, beta: { instance: 'b1', said: 'Beta answer' }, last: { instance: 'l1', said: 'Last answer' } };
  current = 'last'; sent = []; calls = [];
  cleanup(); localStorage.clear(); sessionStorage.clear(); titleProfile('');
  localStorage.setItem('hud.seen', '1');
  hub();
});
afterEach(() => { cleanup(); resetPolling(); titleProfile(''); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('gives the conversation on the Chat page an address that a refresh and a fresh browser open again', async () => {
  await open('/v2/chat', { fresh: true });
  await screen.findByText('Last answer');
  await waitFor(() => expect(address()).toBe('/v2/chat?session=last&instance=l1'));
  choose('beta');
  await waitFor(() => expect(address()).toBe('/v2/chat?session=beta&instance=b1'));
  const bookmark = address();
  await open(bookmark);
  await screen.findByText('Beta answer');
  current = 'alpha';
  await open(bookmark, { fresh: true });
  await screen.findByText('Beta answer');
  expect(screen.queryByText('Alpha answer')).toBeNull();
  expect(address()).toBe(bookmark);
  // opening a bookmark reads; it does not change the conversation the rest of the hub uses
  expect(calls.filter(call => !call.startsWith('GET ') && !call.includes('analytics'))).toEqual([]);
});

it('opens the bookmarked conversation, not the one this browser last had', async () => {
  sessionStorage.setItem('nerva.chat.session_id', 'last');
  await open('/v2/chat?session=alpha&instance=a1');
  await screen.findByText('Alpha answer');
  expect(calls).not.toContain('GET /sessions/last/view');
  expect(sessionStorage.getItem('nerva.chat.session_id')).toBe('alpha');
});

it('says that a bookmarked conversation was deleted, and sends nothing to another one', async () => {
  delete chats.beta;
  await open('/v2/chat?session=beta&instance=b1', { fresh: true });
  await screen.findByText(/This chat is no longer available/);
  expect(screen.queryByText('Last answer')).toBeNull();
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'For beta only' } });
  fireEvent.click(composerSend());
  await new Promise(done => setTimeout(done, 50));
  expect(sent.every(body => body.session_id === 'beta')).toBe(true);
  expect(address()).toBe('/v2/chat?session=beta&instance=b1');
  fireEvent.click(screen.getByRole('button', { name: 'Open current chat' }));
  await screen.findByText('Last answer');
  await waitFor(() => expect(address()).toBe('/v2/chat?session=last&instance=l1'));
});

it('does not open a conversation that later took the same id', async () => {
  chats.beta = { instance: 'b2', said: 'Somebody else wrote this' };
  await open('/v2/chat?session=beta&instance=b1', { fresh: true });
  await screen.findByText(/This chat was replaced/);
  expect(screen.queryByText('Somebody else wrote this')).toBeNull();
});

it.each([
  ['/v2/chat?session=..%2F..%2Fsecret', /does not name a chat/],
  ['/v2/chat?session=', /does not name a chat/],
  ['/v2/chat?session=beta&instance=b1&hub=gw_0123456789abcdef', /a chat on another hub/],
])('says why it cannot follow %s and names the chat it shows', async (bookmark, reason) => {
  await open(bookmark, { fresh: true });
  await screen.findByText('Last answer');
  await screen.findByText(reason);
  expect(screen.queryByText('Beta answer')).toBeNull();
  expect(address()).toBe('/v2/chat?session=last&instance=l1');
});

it('opens with Back the conversation of that entry, unless this window holds unsent text', async () => {
  await open('/v2/chat?session=alpha&instance=a1');
  await screen.findByText('Alpha answer');
  fireEvent.click(document.querySelector('[data-frame="masthead"] a[data-area="home"]')!);
  await waitFor(() => expect(address()).toBe('/v2/cockpit'));
  choose('beta');
  await back();
  await screen.findByText('Alpha answer');
  expect(address()).toBe('/v2/chat?session=alpha&instance=a1');

  act(() => { history.pushState(null, '', '/v2/chat?session=beta&instance=b1'); window.dispatchEvent(new PopStateEvent('popstate')); });
  await screen.findByText('Beta answer');
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'Unsent' } });
  await back();
  await screen.findByText(/was not opened, because this window has unsent text/);
  expect(screen.getByText('Beta answer')).toBeTruthy();
  expect((document.querySelector('[data-composer]') as HTMLTextAreaElement).value).toBe('Unsent');
  expect(address()).toBe('/v2/chat?session=beta&instance=b1');
});

it('keeps this chat and says so when Back names one that is gone', async () => {
  await open('/v2/chat?session=alpha&instance=a1');
  await screen.findByText('Alpha answer');
  delete chats.beta;
  act(() => { history.pushState(null, '', '/v2/chat?session=beta&instance=b1'); window.dispatchEvent(new PopStateEvent('popstate')); });
  await screen.findByText(/The chat at that address could not be opened/);
  expect(address()).toBe('/v2/chat?session=alpha&instance=a1');
});

it('leaves the conversation out of the address of other pages and out of the page count', async () => {
  await open('/v2/chat?session=alpha&instance=a1&keep=1');
  await screen.findByText('Alpha answer');
  const count = vi.fn(() => true);
  Object.defineProperty(navigator, 'sendBeacon', { configurable: true, value: count });
  trackPageview();
  delete (navigator as any).sendBeacon;
  expect(JSON.parse(await new Promise<string>(done => { const file = new FileReader(); file.onload = () => done(String(file.result)); file.readAsText((count.mock.calls[0] as any)[1]); })).path)
    .toBe('/v2/chat?keep=1');
  for (const link of document.querySelectorAll<HTMLAnchorElement>('[data-frame] a[href^="/v2/"]'))
    if (!link.getAttribute('href')!.startsWith('/v2/chat')) expect(link.getAttribute('href')).not.toContain('session=');
  fireEvent.click(document.querySelector('[data-frame="masthead"] a[data-area="work"]')!);
  await waitFor(() => expect(address()).toBe('/v2/work?keep=1'));
});

it('opens Cinema again after a refresh, over the page it was opened on, and Back leaves it', async () => {
  await open('/v2/cockpit?view=cinema');
  await screen.findByText('Leave cinema');
  expect(address()).toBe('/v2/cockpit?view=cinema');
  fireEvent.click(screen.getByText('Leave cinema'));
  await waitFor(() => expect(screen.queryByText('Leave cinema')).toBeNull());
  expect(address()).toBe('/v2/cockpit');
  fireEvent.keyDown(window, { key: 'm' });
  await screen.findByText('Leave cinema');
  expect(address()).toBe('/v2/cockpit?view=cinema');
  await back();
  await waitFor(() => expect(screen.queryByText('Leave cinema')).toBeNull());
});
