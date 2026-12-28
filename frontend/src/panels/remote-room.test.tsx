// @ts-nocheck
/* H658: a member at another hub reads a room in its order, writes in it once, and is told when that is over. */
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { RoomPeersPanel } from './room-peers';

const LINK = { id: 'l1', room_id: 'r1', room_name: 'Trip', member_id: 'laptop', target_hub: 'a', status: 'active', target_key_fingerprint: 'k', permissions: ['message', 'read'] };
const agent = { kind: 'agent', name: 'jarvis' };
const you = { kind: 'member', name: 'laptop', you: true };
let calls; let pages; let posts;
const never = () => new Promise(() => {});

beforeEach(() => {
  calls = []; pages = []; posts = [];
  global.fetch = vi.fn(async (url, init: any = {}) => {
    const path = String(url).replace(/^.*\/api/, '/api'); const method = init.method || 'GET';
    const answer = ({ status = 200, body }) => ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
    if (path.includes('/links/l1/messages')) {
      calls.push([method, path, init.body ? JSON.parse(init.body) : undefined]);
      const next = (method === 'GET' ? pages : posts).shift();
      return next ? answer(next) : never();
    }
    if (path.endsWith('/api/room-peers')) return answer({ body: { enabled: true, invitations: [], members: [], links: [LINK] } });
    return answer({ status: 404, body: {} });
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('a room of another hub', () => {
  it('shows what is said in its order, each answer with its question, and asks for what comes after', async () => {
    pages = [{ body: { ok: true, last: 5, missed: false, said: [
      { seq: 4, prev: 1, from: { kind: 'person', name: '' }, text: '<b>who comes?</b>' },
      { seq: 5, prev: 4, from: you, text: 'me' }] } },
    { body: { ok: true, last: 9, missed: true, said: [{ seq: 9, prev: 5, from: agent, text: 'good', answers: 5, cut: true }] } }];
    render(<RoomPeersPanel />);
    fireEvent.click(await screen.findByText('room'));
    await screen.findByText(/some older ones are gone/);
    expect(screen.getAllByRole('listitem').map((row) => row.textContent).filter((row) => /^(someone|you|jarvis)/.test(row))).toEqual([
      'someone at that hub: <b>who comes?</b>', 'you: me', 'jarvis to “me”: good [the rest of this message is not shown]']);
    await waitFor(() => expect(calls.map(([, path]) => path)).toEqual(['after=0&wait=0', 'after=5&wait=15', 'after=9&wait=15']
      .map((asked) => `/api/room-peers/links/l1/messages?${asked}`)));
  });

  it('sends a message under one number until the other hub has it', async () => {
    posts = [{ status: 502, body: { ok: false, reason: 'transport_failed' } }, { body: { ok: true, message: { seq: 2, state: 'working' } } },
      { body: { ok: true, message: { seq: 4, state: 'working' } } }];
    render(<RoomPeersPanel />);
    fireEvent.click(await screen.findByText('room'));
    const box = screen.getByLabelText('Write in Trip');
    const send = () => fireEvent.click(screen.getByText('send'));
    fireEvent.change(box, { target: { value: 'hello' } }); send();
    await screen.findByText(/not sent · the other hub does not answer; send it again/);
    expect(box.value).toBe('hello');
    send();
    await waitFor(() => expect(box.value).toBe(''));
    fireEvent.change(box, { target: { value: 'hello' } }); send();                 // said once more, on purpose
    await waitFor(() => expect(calls.filter(([method]) => method === 'POST')).toHaveLength(3));
    const ids = calls.filter(([method]) => method === 'POST').map(([, , body]) => body.client_event_id);
    expect(ids[0]).toBe(ids[1]); expect(ids[2]).not.toBe(ids[1]); expect(ids[0]).toMatch(/^[0-9a-f]{32}$/);
  });

  it('says that the membership was taken back, asks no more, and keeps what was read on the screen', async () => {
    pages = [{ body: { ok: true, last: 2, missed: false, said: [{ seq: 2, prev: 1, from: agent, text: 'hi' }] } },
      { status: 403, body: { ok: false, reason: 'membership_revoked' } }];
    render(<RoomPeersPanel />);
    fireEvent.click(await screen.findByText('room'));
    await screen.findByText(/took this membership back; nothing more comes from it/);
    expect(screen.getByText(/hi$/)).toBeTruthy();
    expect(screen.queryByLabelText('Write in Trip')).toBeNull();
    await new Promise((done) => setTimeout(done, 20));
    expect(calls).toHaveLength(2);
    fireEvent.click(screen.getByText('close'));
    expect(screen.queryByText(/hi$/)).toBeNull();
  });
});
