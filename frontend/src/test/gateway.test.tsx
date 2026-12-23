/* H175 — a window opened on a gateway: where its requests go, what it keeps, and the way back. */
import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { installWindows } from './chat-windows-support';
import { stringProblems } from '../frame/strings';

const ID = 'gw_0123456789abcdef';
const FORWARD = `/api/gateways/${ID}/hub`;
const realLocal = window.localStorage;
const realSession = window.sessionStorage;
const realFetch = window.fetch;
let sent: { url: string; headers: Headers; method: string }[] = [];
const last = () => sent[sent.length - 1];
let answer: (url: string) => Response;
let undo: (() => void)[] = [];

function pretendReload() {
  const reload = vi.fn();
  vi.stubGlobal('location', { origin: window.location.origin, href: window.location.href, hostname: window.location.hostname,
    protocol: window.location.protocol, pathname: window.location.pathname, search: '', reload });
  return reload;
}

/** The page's modules, loaded as a browser loads them for a window with this choice. */
async function openWindow(choice?: unknown) {
  if (choice !== undefined) realSession.setItem('nerva.gateway', typeof choice === 'string' ? choice : JSON.stringify(choice));
  vi.resetModules();
  await import('../gateway-boot');
  const gateway = await import('../gateway');
  return { gateway, client: await import('../api/client'), base: await import('../base-path') };
}

beforeEach(() => {
  realLocal.clear(); realSession.clear(); sent = [];
  answer = () => Response.json({ ok: true }, { headers: { 'X-Nerva-Gateway': 'ok' } });
  window.fetch = vi.fn(async (input: any, init?: RequestInit) => {
    sent.push({ url: String(input), headers: new Headers(init?.headers), method: init?.method || 'GET' });
    return answer(String(input));
  }) as typeof fetch;
  const add = window.addEventListener.bind(window);
  vi.spyOn(window, 'addEventListener').mockImplementation(((type: string, fn: any, options?: any) => {
    add(type, fn, options); undo.push(() => window.removeEventListener(type, fn, options));
  }) as typeof window.addEventListener);
});
afterEach(() => {
  cleanup(); undo.forEach((fn) => fn()); undo = [];
  Object.defineProperty(window, 'localStorage', { value: realLocal, configurable: true });
  Object.defineProperty(window, 'sessionStorage', { value: realSession, configurable: true });
  window.fetch = realFetch;
  delete window.__NERVA_ASK_GATEWAY__; delete window.__NERVA_BASE_PATH__;
  document.documentElement.lang = '';
  vi.unstubAllGlobals(); vi.restoreAllMocks();
});

it('sends every request to this hub until the owner opens a gateway', async () => {
  for (const choice of [undefined, { id: 'local', label: '' }, { id: 'https://evil.example', label: 'x' }, '{broken']) {
    realSession.clear();
    const { gateway, client } = await openWindow(choice);
    expect(gateway.currentGateway()).toBeNull();
    await client.apiGet('/api/nodes');
    expect(last().url).toBe('/api/nodes');
    expect(window.localStorage).toBe(realLocal);
  }
});

it('sends the page\'s requests through this hub to the gateway, and keeps the page and its sign-in here', async () => {
  window.__NERVA_BASE_PATH__ = '/nerva';
  realLocal.setItem('hud.admin_token', 'synthetic-owner');
  const { client, base } = await openWindow({ id: ID, label: 'Homelab' });
  await client.apiGet('/api/nodes?x=1');
  expect(last().url).toBe(`/nerva${FORWARD}/api/nodes?x=1`);
  expect(last().headers.get('X-Admin-Token')).toBe('synthetic-owner');
  await client.apiPost('/chat', { message: 'hi' });
  expect(last()).toMatchObject({ url: `/nerva${FORWARD}/chat`, method: 'POST' });
  for (const path of ['/v2/chat', '/', '/static/a.css', '/sw-v2.js', '/_backup-save', '/api/auth/session', '/api/gateways', `/api/gateways/${ID}/test`, '/workspace/'])
    expect(base.appUrl(path)).toBe('/nerva' + path);
  expect(base.appUrl('/api/authors')).toBe(`/nerva${FORWARD}/api/authors`);
  expect(base.logicalPath('/nerva/v2/chat')).toBe('/v2/chat');
  for (const bad of ['//evil.example/x', 'https://evil.example', '/a\\b']) expect(() => base.appUrl(bad)).toThrow();
});

it('keeps drafts and selections apart per gateway, and shares only this hub\'s sign-in', async () => {
  realLocal.setItem('draft', 'words for this hub');
  realLocal.setItem('hud.user_token', 'synthetic-user');
  const { gateway } = await openWindow({ id: ID, label: 'Homelab' });
  expect(localStorage.getItem('draft')).toBeNull();
  localStorage.setItem('draft', 'words for the gateway');
  (localStorage as any).direct = 'yes';
  sessionStorage.setItem('chat', 'far');
  expect(localStorage.getItem('draft')).toBe('words for the gateway');
  expect(Object.keys(localStorage).sort()).toEqual(['direct', 'draft', 'hud.user_token']);
  expect([localStorage.length, 'draft' in localStorage, 'other' in localStorage]).toEqual([3, true, false]);
  expect([0, 1, 2, 3].map((i) => localStorage.key(i)).filter(Boolean)).toHaveLength(3);
  expect(realLocal.getItem('draft')).toBe('words for this hub');
  localStorage.clear();
  expect(Object.keys(localStorage)).toEqual(['hud.user_token']);
  expect(realLocal.getItem('draft')).toBe('words for this hub');

  const heard: (string | null)[] = [];
  window.addEventListener('storage', (ev) => heard.push(ev.key));
  window.dispatchEvent(new StorageEvent('storage', { key: 'draft', newValue: 'this hub' }));
  window.dispatchEvent(new StorageEvent('storage', { key: `gw:${ID}:draft`, newValue: 'far' }));
  expect(heard).toEqual(['draft']);

  localStorage.setItem('left', 'behind');
  gateway.forgetGateway(ID);
  expect(Object.keys(realLocal).sort()).toEqual(['draft', 'hud.user_token']);
  expect(Object.keys(realSession)).toEqual(['nerva.gateway']);
});

it('opens a chat window on the same hub as the window it came from', async () => {
  for (const [choice, key] of [[{ id: ID, label: 'Homelab' }, `gw:${ID}:nerva.chat.session_id`],
    [{ id: 'local', label: '' }, 'nerva.chat.session_id']] as const) {
    realSession.clear();
    await openWindow(choice);
    const { openChatWindow } = await import('../chat-window');
    const kept = new Map<string, string>();
    const child = { opener: window, sessionStorage: { clear: () => kept.clear(), setItem: (k: string, v: string) => kept.set(k, v) },
      location: { replace: vi.fn() }, close: vi.fn() };
    vi.stubGlobal('open', vi.fn(() => child));
    expect(openChatWindow('alpha', 'one', null)).toBe(true);
    expect(child.location.replace).toHaveBeenCalledWith('/v2/chat');
    expect(kept.get(key)).toBe('alpha');
    expect(kept.get(key.replace('session_id', 'popout'))).toBe('1');
    expect(JSON.parse(kept.get('nerva.gateway')!)).toEqual(choice);
  }
});

it('windows on different hubs neither share a chat nor hear its text', async () => {
  const windows = installWindows();
  try {
    const states: string[][] = [];
    for (const choice of [{ id: 'local', label: '' }, { id: ID, label: 'Homelab' }]) {
      realSession.clear();
      await openWindow(choice);
      const { claimChat } = await import('../chat-ownership');
      const seen: string[] = [];
      states.push(seen);
      const claim = claimChat({ principal: 'owner', session: 'alpha', instance: 'one', popout: false },
        { onState: state => { seen.push(state); }, yields: () => false, canMove: () => true, release: () => {}, draft: () => 'words',
          draftMoved: () => {}, onDraft: () => {}, onChanged: () => {} });
      undo.push(() => claim.stop());
      expect(await claim.ready).toBe('owner');
      claim.changed();
    }
    expect(states).toEqual([['owner'], ['owner']]);
    expect(new Set(windows.heard.map(message => message.name)).size).toBe(2);
    // The floating window of another hub does not answer an offer.
    const { receivePopout, floatingChat } = await import('../chat-popout');
    undo.push(receivePopout(() => 'keep', () => ({ session: 'alpha', instance: 'one' })));
    expect(await floatingChat()).toEqual({ session: 'alpha', instance: 'one' });
    realSession.clear();
    await openWindow({ id: 'local', label: '' });
    expect(await (await import('../chat-popout')).floatingChat()).toBeNull();
  } finally { windows.remove(); }
});

it('a new window asks once where to open, and stays here when it gets no usable answer', async () => {
  const ask = async (reply: () => Response) => {
    realSession.clear(); window.__NERVA_ASK_GATEWAY__ = true;
    const { gateway } = await openWindow();
    expect(gateway.gatewayUndecided()).toBe(true);
    answer = reply;
    return [await gateway.chooseGateway(), JSON.parse(realSession.getItem('nerva.gateway') || 'null')?.id ?? null, gateway.gatewayUndecided()];
  };
  expect(await ask(() => Response.json({ gateway: { id: ID, label: 'Homelab' } }))).toEqual([true, ID, false]);
  expect(last().url).toBe('/api/gateways/launch');
  expect(await ask(() => Response.json({ gateway: null }))).toEqual([false, 'local', false]);
  expect(await ask(() => Response.json({ gateway: { id: '../evil', label: '' } }))).toEqual([false, 'local', false]);
  // Not signed in yet: the page asks again after the sign-in reloads it.
  expect(await ask(() => Response.json({}, { status: 401 }))).toEqual([false, null, true]);
  delete window.__NERVA_ASK_GATEWAY__;
  realSession.clear();
  expect((await openWindow()).gateway.gatewayUndecided()).toBe(false);
});

it('shows on every page which gateway is open, says when it fails, and leads back', async () => {
  const { gateway, client } = await openWindow({ id: ID, label: 'Homelab' });
  const { GatewayBar } = await import('../gateway-bar');
  const reload = pretendReload();
  render(<GatewayBar />);
  expect(screen.getByRole('status').textContent).toBe('This window is on Homelab');
  expect(screen.queryByRole('alert')).toBeNull();

  answer = () => Response.json({ error: 'gateway_unreachable', message: 'x' }, { status: 502, headers: { 'X-Nerva-Gateway': 'gateway_unreachable' } });
  await act(async () => { await client.apiGet('/api/nodes').catch(() => {}); });
  expect((await screen.findByRole('alert')).textContent).toBe('The hub does not answer.');
  act(() => { document.documentElement.lang = 'ro'; });
  await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Hub-ul nu răspunde.'));
  answer = () => Response.json({}, { headers: { 'X-Nerva-Gateway': 'ok' } });
  await act(async () => { await client.apiGet('/api/nodes'); });
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());

  answer = () => Response.json({ error: 'offline' }, { status: 500 });   // the way back needs no answer
  fireEvent.click(screen.getByRole('button', { name: 'Folosește hub-ul acesta' }));
  await waitFor(() => expect(reload).toHaveBeenCalled());
  expect(last().url).toBe('/api/gateways/local/use');
  expect(JSON.parse(realSession.getItem('nerva.gateway')!).id).toBe('local');
  expect(gateway.currentGateway()?.id).toBe(ID);   // until the page has loaded again
});

it('has every gateway sentence in English and Romanian', async () => {
  const { GATEWAY_STRINGS } = await import('../gateway-strings');
  expect(stringProblems(GATEWAY_STRINGS)).toEqual([]);
});
