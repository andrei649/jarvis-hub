import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';

// The whole page is mounted: on a busy machine one step can take longer than the default second.
configure({ asyncUtilTimeout: 4000 });

/* H060 — the page shows what the hub keeps unsent. The hub below follows the contract of
   tests/test_h060_hold_after_stop.py: one list, a pause set by Stop, a message sent once. */

const streams: Array<{ body: any; turn: string; event: (frame: any) => void }> = [];
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  const postStream = (_path: string, body: any, event: (frame: any) => void, opts: any) => new Promise<void>(() => {
    streams.push({ body, event, turn: opts?.turnId });
  });
  return { ...actual, apiGet: () => Promise.resolve({}), postStream, postReconnectStream: postStream };
});

const hub = { paused: false, items: [] as any[], older: false, down: false as boolean | 'gateway' | 'silent', stops: [] as any[], posts: [] as Array<[string, any]> };
const held = () => ({ ok: true, session_id: 'chat', session_instance: 'one', paused: hub.paused,
  items: hub.items.map(item => ({ surface: 'web', agent: 'jarvis', state: 'held', ...item })) });

beforeEach(() => {
  Object.assign(hub, { paused: false, items: [], older: false, down: false, stops: [], posts: [] });
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (hub.down === 'gateway') return new Response('', { status: 502 });      // a proxy answers for the hub
    if (hub.down === 'silent') return new Promise<Response>((_, reject) => init.signal?.addEventListener('abort', () => reject(init.signal.reason)));
    if (hub.down) throw new TypeError('Failed to fetch');
    if (path === '/chat/interrupt') {
      hub.stops.push(body);
      if (hub.older && 'hold' in body) return Response.json({ detail: 'extra' }, { status: 422 });
      hub.paused = !hub.older;
      return Response.json({ ok: true, interrupted: 1, ...(hub.older ? {} : { held: true }) });
    }
    if (path.startsWith('/chat/held')) {
      if (hub.older) return Response.json({ detail: 'Not Found' }, { status: 404 });
      if (init.method === 'POST') hub.posts.push([path, body]);
      if (path === '/chat/held/resume') hub.paused = false;
      else if (path.endsWith('/drop')) hub.items = hub.items.filter(item => !path.includes(item.id));
      else if (init.method === 'POST') hub.items.push({ id: 'c'.repeat(32), number: hub.items.length + 1, text: body.text, agent: body.agent });
      return Response.json(held());
    }
    return Response.json({ ok: true });
  }));
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, '', '/v2/chat');
  streams.length = 0;
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

const composer = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
async function open() {
  render(<App />);
  await waitFor(() => expect(composer()).toBeTruthy());
  act(() => { window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: { sessionId: 'chat', sessionInstance: 'one', turns: [] } })); });
}
function send(text: string) {
  fireEvent.change(composer(), { target: { value: text } });
  fireEvent.keyDown(composer(), { key: 'Enter', code: 'Enter' });
}
const waiting = () => document.querySelector('[data-staged="held-on-hub"]');
const end = (stream: number, more: any) => act(() => streams[stream].event({ type: 'end', text: 'Done', agent: 'jarvis', session_id: 'chat', session_instance: 'one', ...more }));

it('shows what waits on the hub after Stop and sends one of it, once, by its id', async () => {
  await open();
  send('First');
  await waitFor(() => expect(streams).toHaveLength(1));
  send('Second');                                         // it waits behind the first on the hub
  await waitFor(() => expect(streams).toHaveLength(2));
  fireEvent.click(screen.getAllByRole('button', { name: 'Stop this reply' })[0]);
  await waitFor(() => expect(hub.stops).toEqual([{ turn_id: streams[0].turn, hold: true }]));
  end(0, { text: 'Interrupted.', notices: [{ code: 'turn_interrupted', text: 'x' }] });
  hub.items = [{ id: 'a'.repeat(32), number: 1, text: 'Second' }];
  end(1, { text: 'Held, not sent (#1).', held: { state: 'held', id: 'a'.repeat(32), number: 1, waiting: 1 } });

  await waitFor(() => expect(waiting()?.textContent).toContain('1 message waits unsent.'));
  expect(waiting()!.textContent).toContain('You stopped a reply here.');
  expect(waiting()!.textContent).toContain('Message #1: Second');
  expect(document.querySelector('[data-composer-send]')?.textContent).toBe('Hold');

  const button = screen.getByRole('button', { name: 'Send this message' });
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(() => expect(streams).toHaveLength(3));
  expect(streams[2].body).toMatchObject({ message: 'Second', held_id: 'a'.repeat(32), agent: 'jarvis', session_id: 'chat', expected_session_instance: 'one' });
  hub.items = []; hub.paused = false;
  end(2, {});
  await waitFor(() => expect(waiting()).toBeNull());
  expect(streams).toHaveLength(3);
}, 20_000);

it('draws the list of a chat that was paused elsewhere, lets the owner drop, choose the recipient or resume', async () => {
  hub.paused = true;
  hub.items = [{ id: 'a'.repeat(32), number: 1, text: 'from the phone', surface: 'telegram' },
    { id: 'b'.repeat(32), number: 2, text: 'for another agent', agent: 'athena' },
    { id: 'd'.repeat(32), number: 3, text: 'cut off', state: 'unconfirmed' }];
  await open();
  await waitFor(() => expect(waiting()?.textContent).toContain('2 messages wait unsent.'));
  expect(waiting()!.textContent).toContain('telegram');
  expect(screen.getAllByRole('button', { name: 'Send this message' }).map(item => (item as HTMLButtonElement).disabled)).toEqual([false, true]);
  expect(waiting()!.textContent).toContain('It may have had effects');

  fireEvent.click(screen.getAllByRole('button', { name: 'Discard' })[0]);
  await waitFor(() => expect(waiting()?.textContent).not.toContain('from the phone'));
  fireEvent.click(screen.getByRole('button', { name: 'Resume chat' }));
  await waitFor(() => expect(waiting()?.textContent).not.toContain('You stopped a reply here.'));
  expect(hub.posts.map(([path]) => path)).toEqual([`/chat/held/${'a'.repeat(32)}/drop`, '/chat/held/resume']);
  expect(streams).toHaveLength(0);
}, 20_000);

it('keeps a message on the hub when follow-ups are held on purpose, and in the tab with an older hub', async () => {
  await open();
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/chat/held?session_id=chat'), expect.anything()));
  fireEvent.click(await screen.findByRole('button', { name: /Options/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold follow-ups' }));
  send('First');
  await waitFor(() => expect(streams).toHaveLength(1));
  send('Keep this');
  await waitFor(() => expect(waiting()?.textContent).toContain('Keep this'));
  expect(hub.posts[0][1]).toMatchObject({ session_id: 'chat', text: 'Keep this', agent: 'jarvis', expected_session_instance: 'one' });
  expect(composer().value).toBe('');

  hub.older = true;
  send('Only here');
  expect(await screen.findByText('1 held follow-up')).toBeTruthy();
  expect(streams).toHaveLength(1);
}, 20_000);

it('says what became of a message the hub neither ran nor kept, and leaves its text readable', async () => {
  await open();
  send('One too many');
  await waitFor(() => expect(streams).toHaveLength(1));
  end(0, { text: 'Not sent and not kept: 32 messages already wait in this chat.', held: { state: 'full', id: '', number: 0, waiting: 32 } });
  await waitFor(() => expect(document.body.textContent).toContain('Not sent and not kept'));
  expect(document.body.textContent).toContain('One too many');
}, 20_000);

it('offers a Stop again when the hub was out of reach, and says when it arrived', async () => {
  await open();
  send('First');
  await waitFor(() => expect(streams).toHaveLength(1));
  hub.down = true;
  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  await waitFor(() => expect(document.body.textContent).toContain('Stop could not be confirmed'));
  expect(hub.stops).toHaveLength(0);
  hub.down = false;
  act(() => { window.dispatchEvent(new Event('online')); });
  await waitFor(() => expect(document.body.textContent).toContain('The hub answered again and stopped this reply.'));
  expect(hub.stops).toEqual([{ turn_id: streams[0].turn, hold: true }]);
}, 20_000);

it.each([true, 'gateway', 'silent'] as const)('keeps what is written while a Stop waits for the hub (%s), and hands it over unsent when the hub answers', async down => {
  await open();
  send('First');
  await waitFor(() => expect(streams).toHaveLength(1));
  hub.down = down;
  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  if (down !== 'silent') await waitFor(() => expect(document.body.textContent).toContain('Stop could not be confirmed'));
  expect(document.querySelector('[data-composer-send]')?.textContent).toBe('Hold');
  send('Later');
  expect(await screen.findByText('1 held follow-up')).toBeTruthy();
  expect(composer().value).toBe('');
  expect(streams).toHaveLength(1);
  await waitFor(() => expect(document.body.textContent).toContain('Stop could not be confirmed'));

  hub.down = false;
  act(() => { window.dispatchEvent(new Event('online')); });
  await waitFor(() => expect(waiting()?.textContent).toContain('Message #1: Later'));
  expect(screen.queryByText('1 held follow-up')).toBeNull();
  expect(hub.posts.map(([path, body]) => [path, body.text])).toEqual([['/chat/held', 'Later']]);
  expect(streams).toHaveLength(1);                         // nothing was sent by itself
  const button = screen.getByRole('button', { name: 'Send this message' });
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(streams[1].body).toMatchObject({ message: 'Later', held_id: 'c'.repeat(32) });
}, 20_000);

it('stops a turn on a hub from before the hold', async () => {
  hub.older = true;
  await open();
  send('First');
  await waitFor(() => expect(streams).toHaveLength(1));
  fireEvent.click(screen.getByRole('button', { name: 'Stop this reply' }));
  await waitFor(() => expect(hub.stops).toEqual([{ turn_id: streams[0].turn, hold: true }, { turn_id: streams[0].turn }]));
  expect(waiting()).toBeNull();
}, 20_000);
