/* H181 — click a notification action and return to the correct session once. The real App raises the
   notifications and the real service worker (public/sw-v2.js) handles their clicks; the browser around
   them is a stand-in. e2e/notifications.spec.ts does the same in Chromium. */
import React from 'react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { DECISION_POLL_MS, useDesktopDecisionNotifications } from '../desktop';
import { composerSend } from '../home/talk/test-support';
import { followNotes, notifyOwner, readNotePrefs, saveNotePrefs } from '../notifications';
import { NotificationSettings } from '../panels/notification-settings';
import { resetPolling } from '../signals/poll';

vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {}, status: 'idle' }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null, ConsolePanel: ({ panelId }: { panelId: string }) => <div>Panel {panelId}</div> }));

type Shown = { title: string; body: string; tag: string; silent: boolean; actions: Array<{ action: string; title: string }>; data: any; close(): void };
type Window = { url: string; frameType: string; focus: ReturnType<typeof vi.fn>; postMessage(data: unknown, ports?: Transferable[]): void };
let tray: Shown[];
let windows: Window[];
let opened: string[];
let worker: Record<string, (event: any) => void>;
let page: Window;
let permission: string;
let away: boolean;
let requests: Array<{ path: string; method: string }>;
let end: Record<string, unknown>;

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const tick = () => act(async () => { await new Promise(done => setTimeout(done, 20)); });
/** One click, as the browser hands it to the worker. */
async function click(note: Shown, action = '') {
  let done: Promise<unknown> = Promise.resolve();
  worker.notificationclick({ notification: note, action, waitUntil: (work: Promise<unknown>) => { done = work; } });
  await act(async () => { await done; await new Promise(next => setTimeout(next, 20)); });
}

beforeEach(() => {
  cleanup(); resetPolling(); localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  tray = []; opened = []; requests = []; permission = 'granted'; away = true; worker = {};
  end = { type: 'end', session_id: 'alpha', session_instance: 'a1', text: 'Done', outcome: { completion: { kind: 'answered', explanation: '', severity: 'info', unanswered_tool_results: 0 } } };
  const container = new EventTarget() as any;
  page = { url: 'http://localhost:3000/v2/chat', frameType: 'top-level', focus: vi.fn(async () => page),
    postMessage: (data, ports = []) => { container.dispatchEvent(Object.assign(new Event('message'), { data, ports })); } };
  windows = [page];
  const registration = { active: {}, getNotifications: async () => [...tray],
    showNotification: async (title: string, options: any) => {
      const note: Shown = { title, ...options, close: () => { tray = tray.filter(item => item !== note); } };
      tray = [...tray.filter(item => item.tag !== options.tag), note];
    } };
  container.getRegistration = async () => registration;
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: container });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: async (...args: any[]) => args[args.length - 1]({}) } });
  vi.stubGlobal('isSecureContext', true);
  vi.stubGlobal('Notification', { get permission() { return permission; }, requestPermission: vi.fn(async () => permission) });
  vi.spyOn(document, 'hasFocus').mockImplementation(() => !away);
  const self = { registration: { scope: 'http://localhost:3000/' }, location: { origin: 'http://localhost:3000' },
    addEventListener: (name: string, handler: any) => { worker[name] = handler; },
    clients: { matchAll: async () => windows, openWindow: async (url: string) => { opened.push(url); } } };
  new Function('self', 'caches', readFileSync(join(process.cwd(), 'public/sw-v2.js'), 'utf8'))(self, {});
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost:3000');
    requests.push({ path: url.pathname, method: init?.method || 'GET' });
    const id = /^\/sessions\/(alpha|beta)\/view$/.exec(url.pathname)?.[1];
    if (id) return json(200, { session: id, session_instance: id === 'alpha' ? 'a1' : 'b1', turns: [{ role: 'assistant', content: `${id} answer` }] });
    if (url.pathname.startsWith('/chat/stream')) return new Response(`data: ${JSON.stringify(end)}\n\n`);
    return json(200, {});
  }));
  saveNotePrefs({ ...readNotePrefs(), on: true });
});
afterEach(() => {
  cleanup(); resetPolling(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals();
  delete (navigator as any).serviceWorker; delete (navigator as any).locks;
  history.replaceState(null, '', '/v2/');
});

async function openChat(id: string) {
  history.replaceState(null, '', `/v2/chat?session=${id}`);
  render(<App />);
  await screen.findByText(`${id} answer`);
}
async function finishTurn(question = 'A private question') {
  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: question } });
  fireEvent.click(composerSend());
  await waitFor(() => expect(tray).toHaveLength(1));
}

it('says that a reply is ready, and a click returns to its conversation once', async () => {
  await openChat('alpha');
  await finishTurn();
  const [note] = tray;
  expect(note.title).toBe('A reply is ready');
  expect(note.actions).toEqual([{ action: 'chat', title: 'Open the conversation' }]);
  // a lock screen shows these to anyone
  expect(note.title + note.body + note.tag).not.toMatch(/private question|Done/i);
  fireEvent.click(document.querySelector('[data-frame="masthead"] a[data-area="work"]')!);
  await waitFor(() => expect(location.pathname).toBe('/v2/work'));
  const before = history.length;
  requests = [];
  await click(note, 'chat');
  await waitFor(() => expect(location.pathname + location.search).toBe('/v2/chat?session=alpha&instance=a1'));
  expect(page.focus).toHaveBeenCalledTimes(1);
  await click(note, 'chat');   // the browser repeats the event
  await click(note);
  expect(history.length).toBe(before + 1);
  expect(page.focus).toHaveBeenCalledTimes(1);
  expect(opened).toEqual([]);
  expect(tray).toEqual([]);
  expect(requests.filter(request => request.method !== 'GET')).toEqual([]);
});

it('leads to the conversation that holds the reply when a command moved it to another one', async () => {
  await openChat('alpha');
  end = { ...end, session_id: 'beta', session_instance: 'b1', text: 'beta answer' };   // /retry answers in a copy
  await finishTurn('/retry');
  await waitFor(() => expect(location.search).toBe('?session=beta&instance=b1'));
  await click(tray[0], 'chat');
  expect(opened).toEqual([]);
  expect(page.focus).toHaveBeenCalledTimes(1);
  expect(location.search).toBe('?session=beta&instance=b1');
});

it('opens the conversation in a new window when no open page shows it, and leaves the others alone', async () => {
  await openChat('alpha');
  await finishTurn();
  const [note] = tray;
  cleanup();                       // that page is closed; one on another conversation is open
  await openChat('beta');
  await click(note, 'chat');
  await click(note, 'chat');
  expect(opened).toEqual(['http://localhost:3000/v2/chat?session=alpha&instance=a1']);
  expect(location.search).toBe('?session=beta&instance=b1');
  expect(page.focus).not.toHaveBeenCalled();
});

it('leaves out a page that does not answer, a frame, another application and the floating window', async () => {
  await openChat('alpha');
  await finishTurn();
  const mute = (url: string, frameType = 'top-level'): Window => ({ url, frameType, focus: vi.fn(), postMessage: vi.fn() });
  windows = [mute('http://localhost:3000/v2/chat'), mute('http://localhost:3000/v2/chat', 'nested'), mute('http://localhost:3000/docs'),
    mute('http://localhost:3000/v2/chat?desktop=floating')];
  await click(tray[0]);
  expect(opened).toEqual(['http://localhost:3000/v2/chat?session=alpha&instance=a1']);
  expect(windows.map(other => (other.postMessage as any).mock.calls.length)).toEqual([1, 0, 0, 0]);
});

it.each([
  ['failed', () => { (end.outcome as any).completion.kind = 'failed'; }, 'A reply did not finish'],
  ['a dropped reply', () => { end = { type: 'token', text: 'Half' }; }, 'A reply did not finish'],
])('says that a reply did not finish: %s', async (_name, change, title) => {
  change();
  localStorage.setItem('nerva.chat.reconnect', 'off');
  await openChat('alpha');
  await finishTurn();
  expect(tray[0].title).toBe(title);
  expect(tray[0].data).toMatchObject({ open: 'chat', session: 'alpha', instance: 'a1' });
});

it('leads a decision raised in a conversation to its card, or to the conversation, and never decides', async () => {
  end.pending_approvals = [7];
  await openChat('alpha');
  await finishTurn();
  const [note] = tray;
  expect(note.title).toBe('Nerva needs a decision');
  expect(note.actions.map(action => action.title)).toEqual(['Review in Nerva', 'Open the conversation']);
  requests = [];
  await click(note, 'review');
  await waitFor(() => expect(location.pathname + location.search).toBe('/v2/console/decision-inbox?card=7'));
  expect(requests.filter(request => request.method !== 'GET')).toEqual([]);
  await click({ ...note, data: { ...note.data, nonce: 'c'.repeat(32) } }, 'chat');
  await waitFor(() => expect(location.pathname + location.search).toBe('/v2/chat?session=alpha&instance=a1'));
});

it('says nothing while the owner looks at the page, when it is off, and for a kind that is off', async () => {
  const about = { kind: 'finished' as const, key: 't1', session: 'alpha' };
  away = false;
  expect(await notifyOwner(about, 'en')).toBe(false);
  away = true;
  saveNotePrefs({ ...readNotePrefs(), finished: false });
  expect(await notifyOwner(about, 'en')).toBe(false);
  saveNotePrefs({ ...readNotePrefs(), finished: true, on: false });
  expect(await notifyOwner(about, 'en')).toBe(false);
  permission = 'denied';
  saveNotePrefs({ ...readNotePrefs(), on: true });
  expect(await notifyOwner(about, 'en')).toBe(false);
  expect(tray).toEqual([]);
  permission = 'granted';
  expect(await notifyOwner(about, 'en')).toBe(true);
  tray[0].close();
  expect(await notifyOwner(about, 'en')).toBe(true);   // said before: true, and not shown again
  expect(tray).toEqual([]);
});

it('never follows an address or a target that a notification should not hold', async () => {
  const note = (data: any): Shown => ({ title: '', body: '', tag: '', silent: false, actions: [], close: () => {}, data });
  const good = { open: 'chat', nonce: 'a'.repeat(32), from: 'b'.repeat(32), hub: '' };
  windows = [];
  for (const data of [null, {}, { ...good, nonce: 'x' }, { ...good, open: 'https://evil.example' }]) await click(note(data));
  expect(opened).toEqual([]);
  await click(note({ ...good, session: '../../evil', url: 'https://evil.example' }));
  await click(note({ ...good, nonce: 'd'.repeat(32), open: 'decisions', card: '7&x=1' }));
  expect(opened).toEqual(['http://localhost:3000/v2/chat', 'http://localhost:3000/v2/console/decision-inbox']);
});

it('never leads a decision of another hub to the card of the same number here', async () => {
  windows = [];
  await click({ title: '', body: '', tag: '', silent: false, actions: [], close: () => {},
    data: { open: 'decisions', card: 7, nonce: 'a'.repeat(32), from: 'b'.repeat(32), hub: 'gw_0123456789abcdef' } });
  expect(opened).toEqual(['http://localhost:3000/v2/console/gateways']);
});

it('ignores a click that is for another hub', async () => {
  const go = vi.fn(), port = { postMessage: vi.fn() };
  const stop = followNotes(() => 2, go);
  page.postMessage({ type: 'notification-seek', target: { open: 'chat', hub: 'gw_0123456789abcdef', nonce: 'n' } }, [port as any]);
  expect(port.postMessage).toHaveBeenCalledWith(0);
  stop();
});

it('takes the notification back when the owner comes to the conversation by himself', async () => {
  await openChat('alpha');
  await finishTurn();
  away = false;
  act(() => { window.dispatchEvent(new Event('focus')); });
  await waitFor(() => expect(tray).toEqual([]));
});

it('says a new decision once in two windows, several together, and takes back one that was decided', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  localStorage.setItem('hud.admin_token', 'test-admin-token');
  let pending = [{ id: 1, title: 'Already waiting' }];
  vi.stubGlobal('fetch', vi.fn(async () => json(200, { pending })));
  function Watch() { useDesktopDecisionNotifications(true); return null; }
  render(<><Watch /><Watch /></>);
  await vi.advanceTimersByTimeAsync(50);
  expect(tray).toEqual([]);
  const shown = vi.spyOn(await navigator.serviceWorker.getRegistration() as any, 'showNotification');
  pending = [...pending, { id: 2, title: 'Send the invoice to Ana' }];
  await vi.advanceTimersByTimeAsync(DECISION_POLL_MS + 100);
  await waitFor(() => expect(tray).toHaveLength(1));
  expect(shown).toHaveBeenCalledTimes(1);
  expect(tray[0].data).toMatchObject({ open: 'decisions', card: 2 });
  expect(JSON.stringify(tray[0])).not.toMatch(/invoice|Ana/);
  pending = [{ id: 1, title: 'Already waiting' }, { id: 3, title: 'x' }, { id: 4, title: 'y' }];
  await vi.advanceTimersByTimeAsync(DECISION_POLL_MS + 100);
  await waitFor(() => expect(tray.map(note => note.title)).toEqual(['Nerva needs 2 decisions']));
  expect(tray[0].data.card).toBeUndefined();
  // the hub lists the first hundred: what is missing from a full list may still wait
  pending = Array.from({ length: 100 }, (_, i) => ({ id: i + 100, title: 'z' }));
  Object.assign(tray[0], { tag: 'nerva:decision:3' }).data.card = 3;
  await vi.advanceTimersByTimeAsync(DECISION_POLL_MS + 100);
  expect(tray.map(note => note.data.card)).toContain(3);
  pending = [];
  await vi.advanceTimersByTimeAsync(DECISION_POLL_MS + 100);
  await waitFor(() => expect(tray).toEqual([]));
});

it('is off until the owner turns it on, asks the browser only then, and says why it cannot', async () => {
  localStorage.removeItem('hud.notifications');
  permission = 'default';
  (Notification.requestPermission as any).mockImplementation(async () => permission);
  let view = render(<NotificationSettings lang="en" />);
  const master = () => screen.getByRole('checkbox', { name: 'Show notifications' }) as HTMLInputElement;
  expect(master().checked).toBe(false);
  expect(Notification.requestPermission).not.toHaveBeenCalled();
  fireEvent.click(master());
  await screen.findByText(/did not allow notifications, so they stay off/);
  expect(readNotePrefs().on).toBe(false);
  (Notification.requestPermission as any).mockImplementation(async () => (permission = 'granted'));
  fireEvent.click(master());
  await waitFor(() => expect(master().checked).toBe(true));
  fireEvent.click(screen.getByRole('checkbox', { name: 'A reply is ready' }));
  fireEvent.click(screen.getByRole('checkbox', { name: /play its sound/ }));
  expect(readNotePrefs()).toMatchObject({ on: true, finished: false, approval: true, sound: false });
  away = false;   // the test is shown while the owner looks at this page, and again when it is pressed again
  for (const _press of [1, 2]) {
    tray = [];
    fireEvent.click(screen.getByRole('button', { name: 'Send a test' }));
    await waitFor(() => expect(tray).toHaveLength(1));
  }
  expect(tray[0].silent).toBe(true);
  await screen.findByText(/The test was handed to this browser/);
  view.unmount();
  for (const [stub, reason] of [
    [() => vi.stubGlobal('isSecureContext', false), /only over https/],
    [() => { vi.stubGlobal('isSecureContext', true); permission = 'denied'; }, /are blocked in this browser/],
    [() => vi.stubGlobal('__TAURI__', { core: {} }), /shows its own notifications/],
  ] as const) {
    stub();
    view = render(<NotificationSettings lang="en" />);
    screen.getByText(reason);
    expect((screen.getByRole('button', { name: 'Send a test' }) as HTMLButtonElement).disabled).toBe(true);
    view.unmount();
  }
  await tick();
});
