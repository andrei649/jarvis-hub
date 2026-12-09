// @ts-nocheck
import React from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SessionsPanel } from '../panels/sessions';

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
