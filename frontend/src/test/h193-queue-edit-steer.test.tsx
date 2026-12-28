import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';

configure({ asyncUtilTimeout: 4000 });   // the whole page is mounted

/* H193 — queue a message, edit it and steer the reply, all while that reply is still being written.
   The hub below follows the contract of tests/test_h193_queue_edit_steer.py. */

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

const hub = { items: [] as any[], older: false, steer: true, posts: [] as Array<[string, any]> };
const answer = (more: object = {}, status = 200) => Response.json({ ok: status === 200, session_id: 'chat', session_instance: 'one',
  paused: false, items: hub.items.map(item => ({ surface: 'web', agent: 'jarvis', state: 'held', ...item })), ...more }, { status });

beforeEach(() => {
  Object.assign(hub, { items: [], older: false, steer: true, posts: [] });
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    const body = init.body ? JSON.parse(init.body) : undefined;
    if (path === '/chat/steer') {
      hub.posts.push([path, body]);
      return hub.steer ? Response.json({ ok: true, status: 'queued', pending: 1, steering: { queue: 'q', position: 1 } })
        : Response.json({ ok: false, status: 'queue_full', pending: 32 }, { status: 409 });
    }
    if (path.startsWith('/chat/held')) {
      if (hub.older) return Response.json({ detail: 'Not Found' }, { status: 404 });
      if (init.method === 'POST') hub.posts.push([path, body]);
      const item = hub.items.find(entry => path.includes(entry.id));
      if (path.endsWith('/drop')) hub.items = hub.items.filter(entry => entry !== item);
      else if (path.endsWith('/edit')) {
        if (!item) return Response.json({ error: 'not_found' }, { status: 404 });
        if (item.text !== body.was) return answer({ held: { state: 'changed' } }, 409);
        item.text = body.text;
      } else if (init.method === 'POST') hub.items.push({ id: String(hub.items.length + 1).repeat(32), number: hub.items.length + 1, text: body.text, agent: body.agent });
      return answer();
    }
    return Response.json({ ok: true });
  }));
  localStorage.clear();
  sessionStorage.clear();
  history.replaceState(null, '', '/v2/chat');
  streams.length = 0;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const composer = () => document.querySelector<HTMLTextAreaElement>('[data-composer]')!;
const type = (text: string) => fireEvent.change(composer(), { target: { value: text } });
const press = (hook: string) => fireEvent.click(document.querySelector(`[${hook}]`)!);
const waiting = () => document.querySelector<HTMLElement>('[data-staged="held-on-hub"]')!;
const box = () => document.querySelector<HTMLTextAreaElement>('[data-held-edit] textarea')!;
const write = (text: string) => fireEvent.change(box(), { target: { value: text } });
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
const end = (stream: number) => act(() => streams[stream].event({ type: 'end', text: 'Done', agent: 'jarvis', session_id: 'chat', session_instance: 'one' }));
/** A chat whose first reply is being written. */
async function running(older = false) {
  hub.older = older;
  render(<App />);
  await waitFor(() => expect(composer()).toBeTruthy());
  act(() => { window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: { sessionId: 'chat', sessionInstance: 'one', turns: [] } })); });
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/chat/held?session_id=chat'), expect.anything()));
  type('First');
  press('data-composer-send');
  await waitFor(() => expect(streams).toHaveLength(1));
}
async function hold(text: string) {
  type(text);
  await waitFor(() => expect(document.querySelector('[data-composer-hold]')).toBeTruthy());
  press('data-composer-hold');
  await waitFor(() => expect(composer().value).toBe(''));
}

it('queues a message, edits it and steers while the reply runs, then sends the edited words once', async () => {
  await running();
  await hold('call the bank');
  await waitFor(() => expect(waiting()?.textContent).toContain('call the bank'));
  press('data-held-edit-open');
  expect(document.activeElement).toBe(box());
  write('call the bank at nine');
  save();
  await waitFor(() => expect(box()).toBeNull());
  expect(waiting().textContent).toContain('call the bank at nine');

  type('answer in euros');
  press('data-composer-steer');
  await waitFor(() => expect(hub.posts[hub.posts.length - 1]).toEqual(['/chat/steer', { message: 'answer in euros', turn_id: streams[0].turn, session_id: 'chat' }]));
  expect(streams).toHaveLength(1);                       // nothing of this started or stopped a turn
  expect(document.querySelector('[data-working]')).toBeTruthy();
  end(0);
  const send = await screen.findByRole('button', { name: 'Send this message' });
  await waitFor(() => expect((send as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(send);
  await waitFor(() => expect(streams).toHaveLength(2));
  expect(streams[1].body).toMatchObject({ message: 'call the bank at nine', held_id: '1'.repeat(32) });
  expect(hub.posts.map(([path]) => path)).toEqual(['/chat/held', `/chat/held/${'1'.repeat(32)}/edit`, '/chat/steer']);
}, 20_000);

it('keeps the new words when the message changed or left the list somewhere else', async () => {
  await running();
  await hold('pay 10');
  await waitFor(() => expect(waiting()?.textContent).toContain('pay 10'));
  press('data-held-edit-open');
  write('pay 30');
  hub.items[0].text = 'pay 20';                          // the phone was faster
  save();
  expect((await screen.findByRole('alert')).textContent).toContain('changed in another window');
  expect(waiting().querySelector('pre')?.textContent).toBe('pay 20');
  expect(box().value).toBe('pay 30');
  write('/status');
  expect((screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled).toBe(true);
  write('pay 35');
  hub.items = [];
  save();
  await waitFor(() => expect(document.querySelector('[data-staged="held-edit-left"]')?.textContent).toContain('pay 35'));
  fireEvent.click(screen.getByRole('button', { name: 'Move to composer' }));
  expect(composer().value).toBe('pay 35');
  expect(streams).toHaveLength(1);
}, 20_000);

it('steers with a queued message and removes it from the queue only once the hub took it', async () => {
  await running();
  await hold('in euros');
  await waitFor(() => expect(waiting()?.textContent).toContain('in euros'));
  hub.steer = false;
  press('data-held-steer');
  await waitFor(() => expect(waiting().textContent).toContain('did not confirm'));
  expect(hub.items).toHaveLength(1);
  hub.steer = true;
  press('data-held-steer');
  await waitFor(() => expect(hub.items).toHaveLength(0));
  expect(hub.posts.filter(([path]) => path === '/chat/steer').map(([, body]) => body.message)).toEqual(['in euros', 'in euros']);
  expect(streams).toHaveLength(1);
}, 20_000);

it('edits a message that waits in this tab while the reply runs, and closes the edit with the sign-in', async () => {
  await running(true);
  await hold('only here');
  const list = () => document.querySelector<HTMLElement>('[data-staged="held-followups"]')!;
  await waitFor(() => expect(list()?.textContent).toContain('only here'));
  press('data-held-edit-open');
  expect((within(list()).getByRole('button', { name: 'Send this follow-up' }) as HTMLButtonElement).disabled).toBe(true);
  write('only here, later');
  save();
  expect(list().querySelector('pre')?.textContent).toBe('only here, later');
  end(0);
  const send = within(list()).getByRole('button', { name: 'Send this follow-up' }) as HTMLButtonElement;
  await waitFor(() => expect(send.disabled).toBe(false));
  fireEvent.click(send);
  await waitFor(() => expect(streams.map(stream => stream.body.message)).toEqual(['First', 'only here, later']));

  await hold('private words');
  press('data-held-edit-open');
  write('more private words');
  localStorage.setItem('hud.user_token', 'other-owner');
  fireEvent.focus(window);
  await waitFor(() => expect(document.body.textContent).not.toContain('private words'));
  expect(box()).toBeNull();
}, 20_000);

it('offers Hold only for plain text that can wait', async () => {
  await running();
  for (const text of ['/status', 'read @file:notes.md', '   ', 'x'.repeat(4097)]) {
    type(text);
    expect(document.querySelector('[data-composer-hold]')).toBeNull();
  }
  type('plain words');
  expect(document.querySelector('[data-composer-hold]')).toBeTruthy();
  end(0);
  await waitFor(() => expect(document.querySelector('[data-working]')).toBeNull());
  type('nothing runs now');
  expect(document.querySelector('[data-composer-hold]')).toBeNull();
}, 20_000);

it('redirects the answer that is being written: the same turn goes on with the words, at once (H236)', async () => {
  await running();
  type('answer in yen');
  press('data-composer-redirect');
  await waitFor(() => expect(hub.posts).toEqual([['/chat/steer', { message: 'answer in yen', turn_id: streams[0].turn, session_id: 'chat', now: true }]]));
  await screen.findByText('[Redirect] answer in yen');
  expect(streams).toHaveLength(1);                       // no second turn, and this one goes on
  expect(document.querySelector('[data-working]')).toBeTruthy();
}, 20_000);
