// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { RoomPeersPanel } from './room-peers';
import { CONSOLE_PANELS } from '../console-routes';

const STATUS = {
  available: true, enabled: true, hub: 'a'.repeat(32), key_fingerprint: 'abcd:ef01:2345:6789', epochs: { room1: 3 },
  invitations: [{ id: 'inv1', room_id: 'room1', member_id: 'ana', status: 'approved', policy: { tools: ['room_read'], permissions: ['dispatch'], max_calls_per_hour: 60 } }],
  members: [{ id: 'm1', room_id: 'room1', member_id: 'ana', member_hub: 'b'.repeat(32), principal: 'roommember:room1:ana@bbbb', status: 'active', key_fingerprint: '1111:2222:3333:4444', policy: { tools: ['room_read'], permissions: ['dispatch'], max_calls_per_hour: 60 } }],
  links: [{ id: 'l1', room_id: 'room9', room_name: 'Garage', member_id: 'me', target_hub: 'c'.repeat(32), status: 'active', target_key_fingerprint: '9999:8888:7777:6666' }],
};

function hub(routes) {
  const calls = [];
  global.fetch = vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
    calls.push({ url: String(url), method, body });
    const answer = routes(String(url), method, body);
    return { ok: answer.status < 400, status: answer.status, json: async () => answer.body };
  });
  return calls;
}

const standard = (url, method) => {
  if (url.endsWith('/api/room-peers') && method === 'GET') return { status: 200, body: STATUS };
  if (url.endsWith('/api/room-peers/invitations')) return { status: 200, body: { ok: true, task_id: 12 } };
  if (url.includes('/bundle')) return { status: 200, body: { ok: true, bundle: 'nrb1.xyz', key_fingerprint: 'abcd:ef01:2345:6789' } };
  if (url.includes('/api/room-peers/members/m1') && method === 'DELETE') return { status: 200, body: { ok: true } };
  if (url.includes('/api/room-peers/links/l1/call')) return { status: 202, body: { ok: false, reason: 'approval_required', task_id: 4 } };
  return { status: 404, body: {} };
};

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('Remote Members panel', () => {
  it('is registered as an admin console panel', () => {
    expect(CONSOLE_PANELS).toContainEqual({ id: 'remote-members', label: 'Remote Members', group: 'Admin', component: 'RoomPeersPanel' });
  });

  it('shows members, links and key fingerprints, never a grant', async () => {
    hub(standard);
    render(<RoomPeersPanel />);
    await screen.findByText('roommember:room1:ana@bbbb');
    expect(screen.getByText(/abcd:ef01:2345:6789/)).toBeTruthy();
    expect(screen.getByText(/9999:8888:7777:6666/)).toBeTruthy();
  });

  it('invites through an approval card, takes the bundle, revokes and calls through a link', async () => {
    const calls = hub(standard);
    render(<RoomPeersPanel />);
    await screen.findByText('roommember:room1:ana@bbbb');
    fireEvent.change(screen.getByLabelText('Room'), { target: { value: 'room1' } });
    fireEvent.change(screen.getByLabelText('Member'), { target: { value: 'bob' } });
    fireEvent.change(screen.getByLabelText('Tools'), { target: { value: 'room_read, room_write' } });
    fireEvent.change(screen.getByLabelText("This hub's address"), { target: { value: 'http://192.168.1.5:8000' } });
    fireEvent.click(screen.getByText('invite…'));
    await screen.findByText(/card #12/);
    const invite = calls.find((c) => c.url.endsWith('/api/room-peers/invitations'));
    expect(invite.body).toEqual({ room_id: 'room1', member_id: 'bob', tools: ['room_read', 'room_write'], permissions: ['dispatch', 'status'], target_url: 'http://192.168.1.5:8000' });
    fireEvent.click(screen.getByText('bundle'));
    await screen.findByText('nrb1.xyz');
    fireEvent.click(screen.getByText('revoke'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url.includes('/api/room-peers/members/m1'))).toBe(true));
    fireEvent.change(screen.getByLabelText('tool'), { target: { value: 'room_write' } });
    fireEvent.click(screen.getByText('call'));
    await screen.findByText(/approval_required/);
  });

  it('invites a hub to keep a copy and stand in, without any tool', async () => {
    const calls = hub(standard);
    render(<RoomPeersPanel />);
    await screen.findByText('roommember:room1:ana@bbbb');
    for (const [label, value] of [['Room', 'room1'], ['Member', 'laptop'], ["This hub's address", 'http://192.168.1.5:8000']]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    }
    expect(screen.getByText('invite…').disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('take the room over when this hub is gone'));
    expect(screen.getByLabelText('keep a copy of the room').checked).toBe(true);          // the one needs the other
    fireEvent.click(screen.getByText('invite…'));
    await screen.findByText(/card #12/);
    const sent = calls.find((c) => c.url.endsWith('/api/room-peers/invitations'));
    expect([sent.body.tools, sent.body.permissions]).toEqual([[], ['follow', 'stand_in']]);
    fireEvent.click(screen.getByLabelText('keep a copy of the room'));
    expect(screen.getByLabelText('take the room over when this hub is gone').checked).toBe(false);
  });

  it('says how long the silence has to be before a room is taken over, and changes it (H475)', async () => {
    let now: any = { ...STATUS.links[0], permissions: ['follow', 'stand_in'], follow: true, wait_seconds: 7200 };
    const calls = hub((url, method, body) => {
      if (url.endsWith('/links/l1/follow') && method === 'PUT') { now = { ...now, ...body }; return { status: 200, body: { ok: true, link: now } }; }
      if (url.endsWith('/api/room-peers')) return { status: 200, body: { ...STATUS, links: [now] } };
      return { status: 404, body: {} };
    });
    render(<RoomPeersPanel />);
    const pick = await screen.findByLabelText('Silence before Garage is taken over');
    expect(pick.selectedOptions[0].textContent).toBe('120 minutes of silence');
    fireEvent.change(pick, { target: { value: '3600' } });
    await screen.findByText('the new time holds from the next round on');
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ on: true, wait_seconds: 3600 });
    await waitFor(() => expect(screen.getByLabelText('Silence before Garage is taken over').value).toBe('3600'));
  });

  it('lets the other hub answer a chat, and hands a conversation over and takes it back', async () => {
    const link = { ...STATUS.links[0], permissions: ['message', 'sessions'] };
    let conversations: any[] = [];
    const calls = hub((url, method, body) => {
      if (url.includes('/sessions/page')) return { status: 200, body: { sessions: [{ id: 'web_1', title: 'Trip' }, { id: 'web_2', title: null }] } };
      if (url.endsWith('/links/l1/chats')) return body.chats.some((c) => c.chat === 'taken') ? { status: 409, body: { ok: false, reason: 'chat_already_given' } } : { status: 200, body: { ok: true } };
      if (url.endsWith('/conversations') && method === 'POST') { conversations = [{ session_id: 'web_1', direction: 'given', state: 'away', peer: 'Home', problem: '' }]; return { status: 200, body: { ok: true } }; }
      if (url.endsWith('/conversations/web_1/back')) {
        if (!body.alone) { conversations = [{ ...conversations[0], problem: 'transport_failed' }]; return { status: 502, body: { ok: false, reason: 'transport_failed' } }; }
        conversations = [{ session_id: 'web_1', direction: 'given', state: 'back', peer: 'Home', owed: true }];
        return { status: 200, body: { ok: true, conversation: { came_back_as: null } } };
      }
      if (url.endsWith('/conversations')) return { status: 200, body: { conversations } };
      if (url.endsWith('/api/room-peers')) return { status: 200, body: { ...STATUS, links: [link] } };
      return { status: 404, body: {} };
    });
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue('telegram:-100:7, telegram:1000');
    render(<RoomPeersPanel />);
    fireEvent.click(await screen.findByText('chats…'));
    await screen.findByText('the other hub answers these chats now');
    expect(calls.find((c) => c.method === 'PUT').body).toEqual({ chats: [{ channel: 'telegram', chat: '-100:7' }, { channel: 'telegram', chat: '1000' }] });
    prompt.mockReturnValue('telegram:taken');
    fireEvent.click(screen.getByText('chats…'));
    await screen.findByText(/another link answers this chat already/);

    expect(screen.getByText('hand over').disabled).toBe(true);
    fireEvent.change(await screen.findByLabelText('Conversation for Garage'), { target: { value: 'web_1' } });
    fireEvent.click(screen.getByText('hand over'));
    await screen.findByText('is at Home');
    expect(screen.queryByText('go on without it')).toBeNull();
    fireEvent.click(screen.getByText('take back'));
    fireEvent.click(await screen.findByText('go on without it'));
    await screen.findByText(/goes on here; Home has yet to hear of it/);
    expect(calls.filter((c) => c.url.endsWith('/back')).map((c) => c.body)).toEqual([{ alone: false }, { alone: true }]);
  });

  it('keeps a copy here, says how it stands in words, and offers no tool call the link does not allow', async () => {
    const link = { ...STATUS.links[0], permissions: ['follow', 'stand_in'] };
    let now = { ...link };
    const calls = hub((url, method, body) => {
      if (url.endsWith('/links/l1/follow') && method === 'PUT') { now = { ...link, follow: body.on, copy: { role: 'replica', last_seq: 12, epoch: 1, host: 'home', problem: '', at: 1800000000 } }; return { status: 200, body: { ok: true, link: now } }; }
      if (url.endsWith('/links/l1/sync')) return { status: 200, body: { ok: true, link: now } };
      if (url.endsWith('/api/room-peers') && method === 'GET') return { status: 200, body: { ...STATUS, links: [now] } };
      return { status: 404, body: {} };
    });
    const view = render(<RoomPeersPanel />);
    fireEvent.click(await screen.findByText('keep a copy here'));
    expect(await screen.findByText(/copy up to message 12 · in step/)).toBeTruthy();
    expect(screen.queryByText('call')).toBeNull();
    fireEvent.click(screen.getByText('copy now'));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url.endsWith('/links/l1/sync'))).toBe(true));
    fireEvent.click(await screen.findByText('stop copying'));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT').map((c) => c.body)).toEqual([{ on: true }, { on: false }]));
    view.unmount();
    expect(calls.some((c) => c.url.includes('/api/rooms/'))).toBe(false);
    for (const [problem, words] of [['transport_failed', /the other hub does not answer/], ['both_hold_it', /promote it once more/], ['something_new', /something_new/]]) {
      now = { ...link, follow: true, copy: { role: 'owner', problem, at: null } };
      const next = render(<RoomPeersPanel />);
      expect(await screen.findByText(words)).toBeTruthy();
      next.unmount();
    }
  });

  it('deletes a copy that parted from its room and copies the room again', async () => {
    let now = { ...STATUS.links[0], permissions: ['follow'], follow: true, copy: { role: 'fenced', last_seq: 3, problem: 'log_divergence', at: null } };
    const calls = hub((url, method) => {
      if (url.endsWith('/api/rooms/room9') && method === 'DELETE') return { status: 200, body: { ok: true, deleted: 'room9' } };
      if (url.endsWith('/links/l1/sync')) { now = { ...now, copy: { role: 'replica', last_seq: 7, problem: '', at: 1800000000 } }; return { status: 200, body: { ok: true, link: now } }; }
      if (url.endsWith('/api/room-peers') && method === 'GET') return { status: 200, body: { ...STATUS, links: [now] } };
      return { status: 404, body: {} };
    });
    const view = render(<RoomPeersPanel />);
    await screen.findByText(/delete the copy and follow the room again/);
    fireEvent.click(screen.getByText('delete the copy…'));
    expect(screen.getByText(/with anything only this hub has of the room/)).toBeTruthy();
    fireEvent.click(screen.getByText('delete'));
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);                              // DELETE is not typed yet
    fireEvent.change(screen.getByPlaceholderText('DELETE'), { target: { value: 'DELETE' } });
    fireEvent.click(screen.getByText('delete'));
    await screen.findByText(/copy up to message 7/);
    expect(calls.filter((c) => c.method !== 'GET').map((c) => [c.method, c.url.replace(/^.*\/api/, '/api')])).toEqual([
      ['DELETE', '/api/rooms/room9'], ['POST', '/api/room-peers/links/l1/sync']]);
    expect(screen.queryByText('delete the copy…')).toBeNull();
    view.unmount();

    // On the hub that holds the room, the room is not what has to go.
    now = { ...now, copy: { role: 'owner', last_seq: 7, problem: 'log_divergence', at: null } };
    render(<RoomPeersPanel />);
    expect(await screen.findByText(/this hub goes on holding the room/)).toBeTruthy();
    expect(screen.queryByText(/delete the/)).toBeNull();
  });
});
