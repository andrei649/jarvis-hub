// @ts-nocheck
/* H438 / H218 — the shared filter in the review, archiving instead of deleting, erasing the
   copies with an approval, the statistics, and the automatic archive with the default project. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { SessionsPanel } from '../panels/sessions';
import { ErasedChats } from '../panels/erase-chats';
import { moreFilter } from '../panels/SessionPrune';

const SET = 'b-0123456789abcdef';
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
const chat = (id, title, extra = {}) => ({ session_id: id, title, revision: '1'.repeat(64), turns: 4, source: 'native',
  last_activity: '2026-09-01T00:00:00+00:00', archived: false, pinned: false, scheduled: false, sessions: 1, empty: false, ...extra });
const STATS = { chats: 6, sessions: 7, messages: 40, archived: 1, pinned: 2, telegram: 1, by_source: { native: 5, hermes: 1 },
  by_model: { 'qwen3.6:27b': 3 }, tokens: 12000, cost_usd: 1.5, tokens_unknown: 0, cost_unknown: 2, transcript_bytes: 2048,
  database_bytes: 3 * 1024 * 1024, deletes_kept: 1, deletes_kept_bytes: 10,
  sweep: { archive_after_days: 30, delete_after_days: 0, delete_awaits_approval: true, last_run_at: null } };
let calls; let on; let defaults;

beforeEach(() => {
  cleanup(); calls = []; on = {}; localStorage.setItem('hud.admin_token', 'owner-token');
  defaults = { archive_after_days: 0, max_days: 3650, project_dir: '', project_problem: null, more: false,
    folders: [{ path: '/work', repository: false }, { path: '/work/garden', repository: true }] };
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = new URL(String(url), 'http://hud.test').pathname;
    const call = { path, method: init.method || 'GET', headers: init.headers, body: init.body ? JSON.parse(init.body) : null };
    calls.push(call);
    if (on[path]) return on[path](call);
    if (path === '/sessions/page') return reply(200, { sessions: [{ id: 'a', title: 'Trip' }], next_cursor: null });
    if (path === '/sessions/prune/review') return reply(200, { chats: [chat('a', 'Trip'), chat('b', 'Bills', { archived: true }), chat('c', 'Cars')],
      total: 3, more: 0, skipped: [], skipped_total: 0, undo: { kept_until_newer_deletes: 10 } });
    if (path === '/sessions/stats') return reply(200, STATS);
    if (path === '/sessions/defaults') return reply(200, defaults);
    if (path === '/sessions/deleted') return reply(200, { sets: [{ set_id: SET, conversations: 1, titles: ['Trip'],
      deleted_at: '2026-12-01T00:00:00+00:00', back: false, readable: true }] });
    if (path.endsWith('/archive')) return reply(200, { ok: true });
    return reply(404, { error: 'not_found' });
  });
});
afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks(); });
const to = (path) => calls.filter((c) => c.path === path);
const press = (name) => fireEvent.click(screen.getByRole('button', { name }));
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('Sessions — manage by filter', () => {
  it('sends every filter field of a rule as the hub names it, and no blank one', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip'); press('delete old chats…');
    type('Days without use', ''); type('Model', ' qwen '); type('Cost at most $', '0.5'); type('Tool calls at least', '3');
    type('Telegram in old chats', 'hide'); type('Whose old chats', 'visitors');
    press('review'); await screen.findByRole('group', { name: 'Review before deleting' });
    expect(to('/sessions/prune/review')[0].body).toEqual({ model: 'qwen', max_cost_usd: 0.5, min_tool_calls: 3, telegram: 'hide', visitors: true });
  });

  it('does not review a rule that says nothing or a number that is not one', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip'); press('delete old chats…');
    type('Days without use', '');
    expect(screen.getByRole('button', { name: 'review' }).disabled).toBe(true);
    type('Tokens at most', '12.5');
    expect(screen.getByRole('button', { name: 'review' }).disabled).toBe(true);
    expect(moreFilter({ min_cost_usd: '-1' })).toBeNull(); expect(moreFilter({ min_cost_usd: '1e9' })).toBeNull();
    expect(moreFilter({ title: '  ' })).toEqual({});
  });

  it('archives the reviewed chats instead, names one that was refused, and deletes nothing', async () => {
    on['/sessions/c/archive'] = () => reply(503, { error: 'the session store is unavailable' });
    render(<SessionsPanel />); await screen.findByText('Trip'); press('delete old chats…'); press('review');
    await screen.findByRole('group', { name: 'Review before deleting' });
    press('archive them instead');
    expect(await screen.findByText(/Archived 1 chat\. They are under archived/)).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toMatch(/not archived · Cars/);
    expect(calls.filter((c) => c.path.endsWith('/archive')).map((c) => c.path)).toEqual(['/sessions/a/archive', '/sessions/c/archive']);
    expect(to('/sessions/prune')).toHaveLength(0);
  });

  it('asks for an approval to erase the copies, after a second click, and says nothing is erased yet', async () => {
    on[`/sessions/deleted/${SET}/purge`] = () => reply(202, { ok: true, pending: '41', existing: false });
    render(<SessionsPanel />); await screen.findByText('Trip'); press('recently deleted…');
    fireEvent.click(await screen.findByRole('button', { name: 'erase Trip for good' }));
    expect(to(`/sessions/deleted/${SET}/purge`)).toHaveLength(0);
    press('ask to erase the copies');
    expect(await screen.findByText(/Nothing is erased yet\. Request 41 waits/)).toBeTruthy();
    expect(to(`/sessions/deleted/${SET}/purge`)[0].headers['X-Admin-Token']).toBe('owner-token');
    expect(screen.getByRole('button', { name: 'bring back Trip' })).toBeTruthy();
  });

  it('counts the store and says what is not known and what waits for approval', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip'); press('statistics…');
    const box = await screen.findByLabelText('Chat statistics');
    expect(box.textContent).toMatch(/6 \(1 archived, 2 pinned, 1 with Telegram\), 40 messages/);
    expect(box.textContent).toMatch(/\$1\.5000 or more: not all is recorded for 2 chats/);
    expect(box.textContent).toMatch(/2\.0 KB of saved chats, 3\.0 MB chat database/);
    expect(box.textContent).toMatch(/archives chats not used for 30 days, deletes nothing until you approve it/);
  });

  it('sets the archive age and picks a default project, and shows why a folder is refused', async () => {
    let refuse = true;
    on['/api/admin/settings/memory'] = (call) => { defaults = { ...defaults, archive_after_days: call.body.values.auto_archive_days }; return reply(200, { updated: 1 }); };
    on['/api/admin/settings/llm'] = (call) => {
      if (refuse) return reply(422, { error: 'invalid settings', details: ['project_dir: there is no such folder'] });
      defaults = { ...defaults, project_dir: call.body.values.project_dir }; return reply(200, { updated: 1 });
    };
    render(<SessionsPanel />); await screen.findByText('Trip'); press('automatic archive and default project…');
    const box = await screen.findByRole('group', { name: 'Automatic archive and default project' });
    const [saveDays, saveFolder] = within(box).getAllByRole('button', { name: 'save' });
    expect(saveDays.disabled && saveFolder.disabled).toBe(true);
    expect([...box.querySelectorAll('datalist option')].map((o) => o.value)).toEqual(['/work', '/work/garden']);
    type('Archive after days', '30'); fireEvent.click(saveDays);
    expect(await screen.findByText(/Chats not used for 30 days are archived from now on/)).toBeTruthy();
    expect(to('/api/admin/settings/memory')[0].body).toEqual({ values: { auto_archive_days: 30 } });
    type('Default project folder', '/work/gone'); fireEvent.click(saveFolder);
    expect((await screen.findByRole('alert')).textContent).toMatch(/not saved · project_dir: there is no such folder/);
    refuse = false; type('Default project folder', '/work/garden'); fireEvent.click(saveFolder);
    expect(await screen.findByText('Your chats now work with /work/garden.')).toBeTruthy();
  });
});

describe('Decision Inbox — erase the copies of deleted chats', () => {
  it('names the chats, and warns when the request names none', () => {
    render(<ErasedChats task={{ kind: 'session.purge', payload: { preview: { chats: 2, copies: 3, set: SET, titles: ['Trip', '<b>Bills</b>'], after: 'No way back.' } } }} />);
    expect(screen.getByRole('region').textContent).toMatch(/2 deleted chats, 3 kept copies.*Trip<b>Bills<\/b>No way back\./);
    cleanup(); render(<ErasedChats task={{ kind: 'session.purge', payload: {} }} />);
    expect(screen.getByRole('alert').textContent).toMatch(/Do not approve it/);
  });
});
