// @ts-nocheck
/* H141 — pick chats, review, delete them together, undo; import several; the list keeps up. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SessionsPanel, REFRESH_MS } from '../panels/sessions';

const rev = (n) => String(n).repeat(64);
const SET = 'b-0123456789abcdef';
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
const chat = (id, title, extra = {}) => ({ session_id: id, title, revision: rev(id === 'a' ? 1 : 2), turns: 4, source: 'native',
  last_activity: '2026-09-01T00:00:00+00:00', archived: false, pinned: false, scheduled: false, sessions: 1, empty: false, ...extra });
const review = (chats, extra = {}) => ({ chats, total: chats.length, more: 0, skipped: [], skipped_total: 0,
  undo: { kept_until_newer_deletes: 10 }, review_sha256: rev(9), ...extra });
let calls; let rows; let on;

beforeEach(() => {
  cleanup(); calls = []; on = {}; localStorage.setItem('hud.admin_token', 'owner-token');
  rows = [{ id: 'a', title: 'Trip' }, { id: 'b', title: 'Bills' }, { id: 'c', title: 'Garden' }];
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = new URL(String(url), 'http://hud.test').pathname;
    const call = { path, method: init.method || 'GET', headers: init.headers, body: init.body ? JSON.parse(init.body) : null };
    calls.push(call);
    if (on[path]) return on[path](call);
    if (path === '/sessions/page') return reply(200, { sessions: rows, next_cursor: null });
    if (path === '/sessions/prune/review') return reply(200, review((call.body.session_ids || ['a']).map((id) => chat(id, rows.find((r) => r.id === id)?.title))));
    if (path === '/sessions/prune') {
      const gone = call.body.chats.map((c) => c.session_id); rows = rows.filter((r) => !gone.includes(r.id));
      return reply(200, { ok: true, set_id: SET, failed: [], undo: { kept_until_newer_deletes: 10 },
        deleted: gone.map((id) => ({ session_id: id, title: id })) });
    }
    if (path === `/sessions/deleted/${SET}/restore`) {
      rows = [{ id: 'a', title: 'Trip' }, { id: 'b', title: 'Bills' }, { id: 'c', title: 'Garden' }];
      return reply(200, { ok: true, set_id: SET, failed: [], restored: [{ session_id: 'a', title: 'Trip', existing: false, recall: 0 }] });
    }
    return reply(404, { error: 'not_found' });
  });
});
afterEach(() => { cleanup(); localStorage.clear(); vi.useRealTimers(); vi.restoreAllMocks(); });
const to = (path) => calls.filter((c) => c.path === path);
const press = (name) => fireEvent.click(screen.getByRole('button', { name }));

describe('Sessions — delete several, undo', () => {
  it('deletes only the ticked chats, after a review, and brings them back with undo', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip');
    expect(screen.getByRole('button', { name: 'delete selected…' }).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('select a')); fireEvent.click(screen.getByLabelText('select b'));
    press('delete selected (2)…');
    const box = await screen.findByRole('group', { name: 'Review before deleting' });
    expect(within(box).getByText('2 chats will be deleted')).toBeTruthy();
    expect(within(box).getByText(/Each chat is backed up before it is deleted/)).toBeTruthy();
    expect(to('/sessions/prune/review')[0].body).toEqual({ session_ids: ['a', 'b'] });
    expect(to('/sessions/prune')).toHaveLength(0);
    press('confirm: delete 2 chats');
    await screen.findByText(/Deleted 2 chats/);
    const sent = to('/sessions/prune')[0];
    expect(sent.headers['X-Admin-Token']).toBe('owner-token');
    expect(sent.body).toMatchObject({ confirm: 'DELETE', chats: [{ session_id: 'a', revision: rev(1) }, { session_id: 'b', revision: rev(2) }] });
    expect(sent.body.request_id).toMatch(/^[0-9a-f-]{36}$/);
    await waitFor(() => expect(screen.queryByText('Trip')).toBeNull());
    expect(screen.getByText('Garden')).toBeTruthy();
    press('undo');
    expect(await screen.findByText(/1 chat back in place/)).toBeTruthy();
    expect(await screen.findByText('Trip')).toBeTruthy();
  });

  it('keeps every chat when the owner does not confirm', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('keep them');
    expect(screen.queryByText('1 chat will be deleted')).toBeNull();
    expect(to('/sessions/prune')).toHaveLength(0);
  });

  it('does not delete a ticked chat that a search hides', async () => {
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('Select all chats shown'));
    fireEvent.change(screen.getByLabelText('Search loaded recent sessions'), { target: { value: 'bills' } });
    press('delete selected (1)…');
    await waitFor(() => expect(to('/sessions/prune/review')[0].body).toEqual({ session_ids: ['b'] }));
  });

  it('shows a fresh review when a chat changed, and deletes nothing before a new confirmation', async () => {
    on['/sessions/prune'] = () => reply(409, { reason: 'changed', changed: [{ session_id: 'a', reason: 'changed' }] });
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('confirm: delete 1 chat');
    expect(await screen.findByText(/A chat changed after the review, so nothing was deleted/)).toBeTruthy();
    expect(to('/sessions/prune/review')).toHaveLength(2); expect(to('/sessions/prune')).toHaveLength(1);
  });

  it('says a chat went in part, and finishes it under the same request id', async () => {
    const part = { session_id: 'a', title: 'Trip', sessions: 1, parts: 2, left: 'root', reason: 'backup_failed' };
    let full = true;
    on['/sessions/prune'] = () => reply(200, full ? { ok: false, set_id: SET, deleted: [], failed: [part], undo: { kept_until_newer_deletes: 10 } }
      : { ok: true, set_id: SET, deleted: [{ session_id: 'a', title: 'Trip' }], failed: [], undo: { kept_until_newer_deletes: 10 } });
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('confirm: delete 1 chat');
    expect(await screen.findByText('Partly deleted: Trip, 1 of 2 parts (its backup could not be written)')).toBeTruthy();
    expect(screen.queryByText(/Not deleted/)).toBeNull(); expect(screen.getByRole('button', { name: 'undo' })).toBeTruthy();
    full = false; press('try the rest again');
    expect(await screen.findByText(/Deleted 1 chat\./)).toBeTruthy(); expect(screen.queryByText(/Partly deleted/)).toBeNull();
    const [first, second] = to('/sessions/prune'); expect(second.body).toEqual(first.body);
  });

  it('names the file that stops a delete, in the words of the hub', async () => {
    const detail = 'The search memory file C:\\Nerva\\vectors.db is damaged, so what it holds can be neither read nor deleted.';
    on['/sessions/prune'] = () => reply(200, { ok: false, set_id: null, deleted: [], undo: { kept_until_newer_deletes: 10 },
      failed: [{ session_id: 'a', title: 'Trip', sessions: 0, parts: 1, left: 'a', reason: 'recall_unavailable', detail }] });
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('confirm: delete 1 chat');
    expect(await screen.findByText(`Not deleted: Trip (${detail})`)).toBeTruthy();
  });

  it('does not say nothing was deleted when an earlier try of the request deleted something', async () => {
    let lose = true;
    on['/sessions/prune'] = () => { if (lose) { lose = false; throw new TypeError('network'); }
      return reply(409, { reason: 'changed', set_id: SET, left: ['root'], changed: [{ session_id: 'a', title: 'Trip', reason: 'changed', sessions: 1, parts: 2, left: 'root' }] }); };
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('confirm: delete 1 chat');
    await screen.findByText(/may be deleted already/); press('try again');
    expect(await screen.findByText(/nothing more was deleted\. What went before that is under "recently deleted"/)).toBeTruthy();
    expect(screen.queryByText(/so nothing was deleted/)).toBeNull();
    expect(to('/sessions/prune/review').map((c) => c.body)).toEqual([{ session_ids: ['a'] }, { session_ids: ['root'] }]);
  });

  it('repeats a lost delete under the same request id', async () => {
    let lose = true;
    on['/sessions/prune'] = () => { if (lose) { lose = false; throw new TypeError('network'); }
      return reply(200, { ok: true, set_id: SET, deleted: [{ session_id: 'a', title: '' }], failed: [], undo: { kept_until_newer_deletes: 1 } }); };
    render(<SessionsPanel />); await screen.findByText('Trip');
    fireEvent.click(screen.getByLabelText('select a')); press('delete selected (1)…');
    await screen.findByText('1 chat will be deleted'); press('confirm: delete 1 chat');
    expect(await screen.findByText(/may be deleted already/)).toBeTruthy(); press('try again');
    expect(await screen.findByText(/Undo works until 1 newer delete is made/)).toBeTruthy();
    const [first, second] = to('/sessions/prune'); expect(second.body).toEqual(first.body);
  });

  it('offers empty and old chats by rule and names what it keeps', async () => {
    on['/sessions/prune/review'] = () => reply(200, review([], { skipped: [{ session_id: 'b', title: 'Bills', reason: 'pinned' }], skipped_total: 1 }));
    render(<SessionsPanel />); await screen.findByText('Trip');
    press('delete empty chats…'); expect(await screen.findByText('Kept: Bills (pinned).')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /confirm: delete/ })).toBeNull(); press('close');
    press('delete old chats…');
    fireEvent.change(screen.getByLabelText('Days without use'), { target: { value: '30' } });
    fireEvent.change(screen.getByLabelText('Source of old chats'), { target: { value: 'hermes' } }); press('review');
    await waitFor(() => expect(to('/sessions/prune/review').map((c) => c.body)).toEqual([
      { empty_only: true }, { older_than_days: 30, source: 'hermes' }]));
  });

  it('lists recent deletes and says which chats could not come back', async () => {
    on['/sessions/deleted'] = () => reply(200, { sets: [{ set_id: SET, conversations: 1, titles: ['Trip'], readable: true, back: false,
      deleted_at: '2026-12-01T00:00:00+00:00' }] });
    on[`/sessions/deleted/${SET}/restore`] = () => reply(200, { ok: false, restored: [], failed: [{ session_id: 'a', reason: 'id_in_use' }] });
    render(<SessionsPanel />); await screen.findByText('Trip');
    press('recently deleted…'); fireEvent.click(await screen.findByRole('button', { name: 'bring back Trip' }));
    expect(await screen.findByText('Not back: a (another chat has its id now)')).toBeTruthy();
  });

  it('keeps the way back to a newer version while an older one is open', async () => {
    on['/sessions/deleted'] = () => reply(200, { sets: [{ set_id: SET, conversations: 1, titles: ['Trip'], readable: true, back: false,
      other_version: true, deleted_at: '2026-12-01T00:00:00+00:00' }] });
    on[`/sessions/deleted/${SET}/restore`] = () => reply(200, { ok: false, restored: [], failed: [{ session_id: 'a', reason: 'other_version' }] });
    render(<SessionsPanel />); await screen.findByText('Trip'); press('recently deleted…');
    expect(await screen.findByText('a different version is open')).toBeTruthy(); expect(screen.queryByText('back already')).toBeNull();
    press('bring back Trip');
    expect(await screen.findByText(/delete that one first, then bring this one back/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'bring back Trip' })).toBeTruthy();
  });
});

describe('Sessions — import several', () => {
  const portable = (id) => JSON.stringify({ schema_version: 1, session_id: id, turns: [] });
  const file = (name, text) => { const bytes = new TextEncoder().encode(text);
    return { name, size: bytes.length, arrayBuffer: async () => bytes.buffer }; };
  const choose = (files) => act(async () => { fireEvent.change(screen.getByLabelText('Choose portable chat JSON'), { target: { files } }); });

  it('imports the ticked chats of several files and undoes one of them', async () => {
    on['/sessions/import'] = (c) => { const id = JSON.parse(c.body.transcript).session_id;
      return c.body.confirm_sha256
        ? reply(201, { session_id: `new-${id}`, revision: rev(5), title: id, turn_count: 1, archived: false, pinned: false, existing: false })
        : reply(200, { preview_sha256: rev(id.length), source_session_id: id, title: id, turn_count: 1, archived: false, pinned: false, legacy: false, existing: false }); };
    render(<SessionsPanel />); await screen.findByText('Trip');
    await choose([file('1.json', portable('one')), file('more.jsonl', `${portable('three')}\n\n${portable('fives')}\n`), file('x.json', '{"my":"notes"}')]);
    fireEvent.click(await screen.findByLabelText('import three'));
    expect(screen.getByText('not a portable Nerva chat')).toBeTruthy();
    expect(to('/sessions/import')).toHaveLength(3);           // the notes file never left the browser
    await act(async () => press('import selected (2)'));
    const confirmed = to('/sessions/import').filter((c) => c.body.confirm_sha256);
    expect(confirmed.map((c) => [JSON.parse(c.body.transcript).session_id, c.body.confirm_sha256])).toEqual([['one', rev(3)], ['fives', rev(5)]]);
    await act(async () => fireEvent.click(await screen.findByRole('button', { name: 'undo import of fives' })));
    expect(to('/sessions/prune')[0].body.chats).toEqual([{ session_id: 'new-fives', revision: rev(5) }]);
    expect(await screen.findByText('import undone')).toBeTruthy();
    on['/sessions/prune'] = () => reply(409, { reason: 'changed' });
    await act(async () => press('undo import of one'));
    expect(await screen.findByText(/this chat was used or changed since the import/)).toBeTruthy();
    const [one, two] = to('/sessions/prune').map((c) => c.body.request_id);
    expect(two).toBe(one);                                    // one deleted set, so one undo slot
  });

  it('undoes the import of a single file, and tries again when the answer is lost', async () => {
    on['/sessions/import'] = (c) => c.body.confirm_sha256
      ? reply(201, { session_id: 'new-one', revision: rev(5), title: 'One', turn_count: 1, archived: false, pinned: false, existing: false })
      : reply(200, { preview_sha256: rev(3), source_session_id: 'one', title: 'One', turn_count: 1, archived: false, pinned: false, legacy: false, existing: false });
    let lose = true;
    on['/sessions/prune'] = () => { if (lose) { lose = false; throw new TypeError('network'); } return reply(200, { ok: true, deleted: [{}], failed: [] }); };
    render(<SessionsPanel />); await screen.findByText('Trip');
    await choose([file('1.json', portable('one'))]);
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm chat restore' }));
    fireEvent.click(await screen.findByRole('button', { name: 'undo import of One' }));
    expect(await screen.findByText(/it may be undone already/)).toBeTruthy();
    press('undo import of One');
    expect(await screen.findByText(/import undone/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'undo import of One' })).toBeNull();
    const [first, second] = to('/sessions/prune'); expect(second.body).toEqual(first.body);
    expect(first.body.chats).toEqual([{ session_id: 'new-one', revision: rev(5) }]);
  });
});

describe('Sessions — the list keeps up', () => {
  const later = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  it('shows a chat another process made without a reload, and waits while a delete is being picked', async () => {
    vi.useFakeTimers();
    render(<SessionsPanel />); await later(0); expect(screen.getByText('Trip')).toBeTruthy();
    rows = [{ id: 'd', title: 'From another window' }, ...rows];
    await later(REFRESH_MS); expect(screen.getByText('From another window')).toBeTruthy();
    const asked = to('/sessions/page').length;
    fireEvent.click(screen.getByLabelText('select a')); await later(REFRESH_MS * 3);
    expect(to('/sessions/page')).toHaveLength(asked);
    fireEvent.click(screen.getByLabelText('select a')); await later(REFRESH_MS);
    expect(to('/sessions/page')).toHaveLength(asked + 1);
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true); await later(REFRESH_MS * 2);
    expect(to('/sessions/page')).toHaveLength(asked + 1);
  });
  it('keeps the list on screen when a refresh fails', async () => {
    vi.useFakeTimers();
    render(<SessionsPanel />); await later(0);
    const asked = to('/sessions/page').length;
    on['/sessions/page'] = () => reply(503, { error: 'down' }); await later(REFRESH_MS * 2);
    expect(to('/sessions/page').length).toBeGreaterThan(asked);
    expect(screen.getByText('Trip')).toBeTruthy(); expect(screen.queryByRole('alert')).toBeNull();
  });
});
