// @ts-nocheck
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../app';
import { SessionsPanel } from '../panels/sessions';
import { DECISION_POLL_MS } from '../desktop';

// For the whole-app test: everything that needs a hub, a canvas or a microphone is quiet.
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', async original => ({ ...await original(), loadJarvisData: async () => ({}),
  createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', async original => ({ ...await original(), useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', async original => ({ ...await original(), FirstRunGate: () => null }));

const revision = 'a'.repeat(64);
const response = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
const rows = [
  { id: 'unread', title: 'Needs review', read_state: 'unread' },
  { id: 'read', title: 'Reviewed', read_state: 'read' },
  { id: 'unmarked', title: 'Imported reply', read_state: 'unmarked' },
  { id: 'empty', title: 'No assistant', read_state: 'empty' },
  { id: 'unknown', title: 'Unknown', read_state: 'unknown' },
];
let calls, nextPut, oldHub, olderPage;
beforeEach(() => {
  cleanup(); localStorage.clear(); localStorage.setItem('hud.admin_token', 'owner-token');
  calls = []; nextPut = null; oldHub = false; olderPage = false;
  global.fetch = vi.fn(async (url, init = {}) => {
    const parsed = new URL(String(url), 'http://hud.test');
    const call = { path: parsed.pathname, params: parsed.searchParams, method: init.method || 'GET', body: init.body, headers: init.headers };
    calls.push(call);
    if (call.path === '/sessions/page') {
      const selected = call.params.has('read_state') && !oldHub ? rows : rows.map(({ read_state, ...row }) => row);
      return response(200, { sessions: olderPage ? call.params.has('cursor') ? selected.slice(1) : selected.slice(0, 1) : selected,
        next_cursor: olderPage && !call.params.has('cursor') ? 'more' : null });
    }
    if (call.path.endsWith('/transcript')) return response(200, { schema_version: 1, session_id: call.path.split('/')[2], scope: 'retained_current_history', redacted: true,
      turn_count: 1, turns: [{ role: 'assistant', content: 'Review text', agent_id: 'nerva', timestamp: '' }],
      ...(!oldHub && call.params.has('read_state') ? {
        read_state: call.path.includes('/unread/') ? 'unread' : call.path.includes('/read/') ? 'read'
          : call.path.includes('/empty/') ? 'empty' : call.path.includes('/unknown/') ? 'unknown' : 'unmarked',
        read_revision: call.path.includes('/empty/') || call.path.includes('/unknown/') ? null : revision,
      } : {}) });
    if (call.path.endsWith('/read-state')) return nextPut || response(200, { session_id: call.path.split('/')[2], read_state: JSON.parse(call.body).read ? 'read' : 'unread', read_revision: revision });
    return response(200, {});
  });
});
afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks(); });
const optIn = async () => { render(<SessionsPanel />); await screen.findByText('Needs review'); fireEvent.click(screen.getByLabelText('Show read status')); await screen.findByLabelText('Read status: unread'); };

it('opts in, persists only the preference, renders every status, and filters loaded unread rows', async () => {
  await optIn();
  expect(calls[0].params.has('read_state')).toBe(false);
  expect(calls.at(-1).params.get('read_state')).toBe('true');
  for (const state of ['unread', 'read', 'unmarked', 'empty', 'unknown']) expect(screen.getByLabelText(`Read status: ${state}`)).toBeTruthy();
  expect(localStorage.getItem('hud.sessions.read-state')).toBe('true');
  fireEvent.change(screen.getByLabelText('Filter loaded sessions by read status'), { target: { value: 'unread' } });
  expect(screen.getByText('Needs review')).toBeTruthy();
  expect(screen.queryByText('Reviewed')).toBeNull();
});

it('marks only from an explicit preview and leaves the review open on manual refresh', async () => {
  await optIn();
  expect(calls.some(call => call.method === 'PUT')).toBe(false);
  fireEvent.click(screen.getByLabelText('preview retained conversation unread'));
  await screen.findByText('Review text');
  expect(calls.find(call => call.path === '/sessions/unread/transcript').params.get('read_state')).toBe('true');
  fireEvent.click(screen.getByLabelText('mark unread as read'));
  await waitFor(() => expect(calls.some(call => call.method === 'PUT')).toBe(true));
  const put = calls.find(call => call.method === 'PUT');
  expect(put.path).toBe('/sessions/unread/read-state');
  expect(JSON.parse(put.body)).toEqual({ revision, read: true });
  await waitFor(() => expect(screen.getAllByLabelText('Read status: read')).toHaveLength(2));
  fireEvent.click(screen.getByLabelText('Reload'));
  await screen.findByText('Review text');
  expect(screen.getByText(/Refresh preview before marking/)).toBeTruthy();
});

it('requires a fresh preview after a stale revision and never changes status optimistically', async () => {
  await optIn(); fireEvent.click(screen.getByLabelText('preview retained conversation unread')); await screen.findByText('Review text');
  let release; nextPut = new Promise(resolve => { release = resolve; });
  fireEvent.click(screen.getByLabelText('mark unread as read'));
  expect(screen.getByLabelText('Read status: unread')).toBeTruthy();
  await act(async () => release(response(409, { error: 'stale_revision' })));
  expect(screen.getByText(/Refresh preview before marking/)).toBeTruthy();
  expect(screen.getByLabelText('mark unread as read').disabled).toBe(true);
  fireEvent.click(screen.getByLabelText('refresh preview unread'));
  await waitFor(() => expect(screen.getByLabelText('mark unread as read').disabled).toBe(false));
});

it('keeps the unread filter after marking and explains why the reviewed row disappeared', async () => {
  await optIn();
  fireEvent.change(screen.getByLabelText('Filter loaded sessions by read status'), { target: { value: 'unread' } });
  fireEvent.click(screen.getByLabelText('preview retained conversation unread'));
  await screen.findByText('Review text');
  fireEvent.click(screen.getByLabelText('mark unread as read'));
  await screen.findByText('Marked unread read. It is hidden by the unread filter.');
  expect(screen.queryByText('Needs review')).toBeNull();
  expect(screen.queryByText('Review text')).toBeNull();
  expect(screen.getByLabelText('Filter loaded sessions by read status').value).toBe('unread');
});

it('marks a reviewed reply unread, but does not offer actions for empty or unknown history', async () => {
  await optIn();
  fireEvent.click(screen.getByLabelText('preview retained conversation read'));
  await screen.findByText('Review text');
  fireEvent.click(screen.getByLabelText('mark read as unread'));
  await waitFor(() => expect(calls.some(call => call.method === 'PUT')).toBe(true));
  expect(JSON.parse(calls.find(call => call.method === 'PUT').body)).toEqual({ revision, read: false });
  fireEvent.click(screen.getByLabelText('preview retained conversation empty'));
  await screen.findByText('Review text');
  expect(screen.queryByLabelText('mark empty as read')).toBeNull();
  fireEvent.click(screen.getByLabelText('preview retained conversation unknown'));
  await screen.findByText('Review text');
  expect(screen.queryByLabelText('mark unknown as unread')).toBeNull();
});

it('refreshes on focus when browsing the first page, and leaves an open review intact', async () => {
  await optIn();
  const before = calls.length;
  act(() => window.dispatchEvent(new Event('focus')));
  await waitFor(() => expect(calls.length).toBeGreaterThan(before));
  expect(calls.at(-1).params.get('read_state')).toBe('true');
  fireEvent.click(screen.getByLabelText('preview retained conversation unread'));
  await screen.findByText('Review text');
  const withPreview = calls.length;
  act(() => window.dispatchEvent(new Event('focus')));
  expect(calls).toHaveLength(withPreview);
  expect(screen.getByText('Review text')).toBeTruthy();
  expect(screen.getByLabelText('mark unread as read').disabled).toBe(false);
});

it('does not drop older loaded pages on focus', async () => {
  olderPage = true; await optIn();
  fireEvent.click(screen.getByLabelText('Load older sessions'));
  await screen.findByText('Reviewed');
  const before = calls.length;
  act(() => window.dispatchEvent(new Event('focus')));
  expect(calls).toHaveLength(before);
  expect(screen.getByText('Reviewed')).toBeTruthy();
});

it('does not invent status or offer marking when an older hub ignores the option', async () => {
  oldHub = true; render(<SessionsPanel />); await screen.findByText('Needs review');
  fireEvent.click(screen.getByLabelText('Show read status'));
  await screen.findByText('Read status is unavailable on this account or hub.');
  expect(screen.queryByLabelText('Read status: unread')).toBeNull();
  expect(screen.queryByLabelText('Filter loaded sessions by read status')).toBeNull();
  fireEvent.click(screen.getByLabelText('preview retained conversation unread'));
  await screen.findByText('Review text');
  expect(screen.queryByLabelText('mark unread as read')).toBeNull();
});

it('a reply finished in the background raises no system notification, and opening Settings leaves it unread', async () => {
  const page = global.fetch;
  const invoke = vi.fn(async () => true);
  const Notification = vi.fn();
  Object.assign(Notification, { permission: 'granted', requestPermission: vi.fn(async () => 'granted') });
  vi.stubGlobal('__TAURI__', { core: { invoke } });       // the desktop shell, with its decision watch on
  vi.stubGlobal('Notification', Notification);
  localStorage.setItem('hud.seen', '1');
  localStorage.setItem('hud.sessions.read-state', 'true');
  sessionStorage.setItem('nerva.chat.session_id', 'here');
  history.replaceState(null, '', '/v2/chat');
  const here = { session_id: 'here', session_instance: 'one', title: 'Here', task: null, notice: null };
  const away = { ...here, session_id: 'unread', session_instance: 'two', title: 'Clinic letter',
    task: { revision: 'r1', status: 'running', agent: 'frigga', updated_at: 1700000000, reason: '' } };
  let finished = false;
  let pending = [];
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    const path = new URL(String(url), 'http://hud.test').pathname;
    if (path === '/sessions/here/view') return response(200, { session: 'here', session_instance: 'one', turns: [] });
    if (path === '/sessions/background') return response(200, { current: here, more: false, scheduler_running: true, items: [finished
      ? { ...away, task: { ...away.task, status: 'done' }, notice: { revision: 'n1', count: 1, updated_at: 1700000001, kind: 'reply' } } : away] });
    if (path === '/autonomy/approvals') return response(200, { pending });
    return page(url, init);
  }));
  const notified = () => invoke.mock.calls.filter(([command]) => command === 'desktop_notify');
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    render(<App />);
    await screen.findByRole('button', { name: 'Background work: 0 new results, 1 active task' });
    finished = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(DECISION_POLL_MS * 2); });
    await screen.findByRole('button', { name: 'Background work: 1 new result, 0 active tasks' });
    expect(notified()).toEqual([]);

    fireEvent.click(screen.getByRole('link', { name: 'Settings' }));
    await waitFor(() => expect(document.title).toBe('Settings · Nerva'));
    await act(async () => { await vi.advanceTimersByTimeAsync(DECISION_POLL_MS); });
    act(() => { history.pushState(null, '', '/v2/console/sessions'); window.dispatchEvent(new PopStateEvent('popstate')); });
    await screen.findByText('Needs review', {}, { timeout: 15000 });       // the page's chunk loads first
    expect(await screen.findByLabelText('Read status: unread')).toBeTruthy();
    expect(calls.filter(call => call.path.endsWith('/read-state'))).toEqual([]);

    // The same watch does speak up for a decision, and only for that.
    pending = [{ id: 'a1', title: 'Send the invoice' }];
    await act(async () => { await vi.advanceTimersByTimeAsync(DECISION_POLL_MS); });
    await waitFor(() => expect(notified()).toHaveLength(1));
    expect(notified()[0][1]).toMatchObject({ kind: 'approval', id: 'a1' });
    expect(JSON.stringify(invoke.mock.calls)).not.toContain('Clinic letter');
    expect(Notification).not.toHaveBeenCalled();
    expect(Notification.requestPermission).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    sessionStorage.clear();
    history.replaceState(null, '', '/');
  }
}, 30000);
