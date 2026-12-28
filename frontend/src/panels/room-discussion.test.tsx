// @ts-nocheck
/* H656 — the Rooms page starts a discussion of the agents, shows what the hub says of it, and stops it. */
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { RoomsPanel } from '../gap';

const RUNNING = { id: 'd1', topic: 'Oak or pine?', agents: ['jarvis', 'friday'], turn: 3, max_turns: 8, replies: 2, running: true,
  reason: '', detail: '', speaking: 'jarvis', ends_by: 1_800_000_000 };

/** A hub with one room. What a test changes in `room` and `said` is what the next request finds. */
function hub(room, said = []) {
  const state = { room: { id: 'r1', name: 'Shelf', agents: ['jarvis', 'friday'], authority_role: 'owner', approval_mode: 'auto', discussion: null, ...room }, said, sent: [], refuse: null };
  localStorage.setItem('hud.admin_token', 'owner');
  global.fetch = vi.fn(async (url, init = {}) => {
    const path = String(url).replace(/^.*\/api/, '/api');
    const answer = (status, json) => ({ ok: status < 400, status, json: async () => json, text: async () => JSON.stringify(json) });
    if ((init.method || 'GET') !== 'GET') {
      state.sent.push({ path, body: init.body ? JSON.parse(init.body) : undefined, owner: init.headers['X-Admin-Token'] });
      if (state.refuse) { const refusal = state.refuse; state.refuse = null; if (refusal instanceof Error) throw refusal; return answer(409, refusal); }
      if (path.endsWith('/discussions')) { state.room = { ...state.room, discussion: RUNNING }; return answer(200, { ok: true, repeated: false, discussion: RUNNING }); }
      state.room = { ...state.room, discussion: { ...RUNNING, running: false, reason: 'stopped', speaking: '' } };
      return answer(200, { ok: true, stopped: 0, discussion_ended: true });
    }
    if (path.includes('/history')) return answer(200, { history: state.said });
    if (path.includes('/replica-state')) return answer(200, {});
    return answer(200, { rooms: [state.room] });
  });
  return state;
}

afterEach(() => { cleanup(); vi.useRealTimers(); localStorage.clear(); });

describe('RoomsPanel — a discussion of the agents (H656)', () => {
  it('starts one with its limits, shows it, and ends it with the stop button', async () => {
    const state = hub({});
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Shelf'));
    fireEvent.change(await screen.findByLabelText('Topic of the discussion'), { target: { value: ' Oak or pine? ' } });
    expect(screen.getByLabelText('Agents who speak, in this order').value).toBe('jarvis, friday');
    fireEvent.change(screen.getByLabelText('minutes'), { target: { value: '5' } });
    fireEvent.click(screen.getByText('let them discuss'));
    await screen.findByText('jarvis is speaking');
    expect(screen.getByText('turn 3 of 8')).toBeTruthy();
    expect(screen.queryByText('let them discuss')).toBeNull();
    const [start] = state.sent;
    expect(start).toMatchObject({ path: '/api/rooms/r1/discussions', owner: 'owner',
      body: { topic: 'Oak or pine?', agents: ['jarvis', 'friday'], max_turns: 8, max_seconds: 300 } });
    fireEvent.click(screen.getByText('stop'));
    await screen.findByText('stopped by you');
    expect(state.sent[1]).toMatchObject({ path: '/api/rooms/r1/stop', owner: 'owner' });
    expect(screen.getByText('let them discuss')).toBeTruthy();
  });

  it('finds a discussion that went on without it, with all that was said, and follows it to its end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const lines = Array.from({ length: 12 }, (_, n) => ({ role: 'assistant', agent: n % 2 ? 'friday' : 'jarvis', text: `line ${n + 1}`, seq: n + 2 }));
    const state = hub({ discussion: { ...RUNNING, turn: 12, max_turns: 13, replies: 12 } }, [{ role: 'user', text: 'Oak or pine?', seq: 1 }, ...lines]);
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Shelf'));
    await screen.findByText('line 1');
    expect(screen.getByText('line 12')).toBeTruthy();
    state.said = [...state.said, { role: 'assistant', agent: 'jarvis', text: 'line 13', seq: 14 }];
    state.room = { ...state.room, discussion: { ...RUNNING, turn: 13, max_turns: 13, replies: 13, running: false, reason: 'turns', speaking: '' } };
    await vi.advanceTimersByTimeAsync(2100);
    await screen.findByText('over: all turns were used');
    await screen.findByText('line 13');
    const asked = global.fetch.mock.calls.length;
    await vi.advanceTimersByTimeAsync(6000);
    expect(global.fetch.mock.calls.length).toBe(asked);
  });

  it('sends a start that got no answer again under the same id, and says why the hub refuses one', async () => {
    const state = hub({ agents: [] });
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Shelf'));
    fireEvent.change(await screen.findByLabelText('Topic of the discussion'), { target: { value: 'Pine?' } });
    fireEvent.change(screen.getByLabelText('Agents who speak, in this order'), { target: { value: 'jarvis friday' } });
    state.refuse = new TypeError('Failed to fetch');
    fireEvent.click(screen.getByText('let them discuss'));
    await screen.findByText('the hub did not answer; try again');
    state.refuse = { ok: false, error: 'not_allowed_now', detail: 'the emergency stop is active' };
    fireEvent.click(screen.getByText('let them discuss'));
    await screen.findByText('the emergency stop is active');
    fireEvent.click(screen.getByText('let them discuss'));
    await screen.findByText('jarvis is speaking');
    const ids = state.sent.map((one) => one.body.client_event_id);
    expect(ids[0]).toMatch(/^[A-Za-z0-9_-]{8,80}$/);
    expect(new Set(ids).size).toBe(1);
  });

  it('shows on a copy what the other hub leads, and offers neither start nor a claim on it', async () => {
    hub({ authority_role: 'replica', discussion: RUNNING });
    render(<RoomsPanel />);
    fireEvent.click(await screen.findByText('Shelf'));
    await screen.findByText('the hub that holds the room leads it');
    expect(screen.queryByText('let them discuss')).toBeNull();
  });
});
