/* H246: the owner decides about a peer's task, answers it, and sees what became of the tasks given to others. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { A2AInboxPanel } from '../gap';

const VIEW = "[A2A inbound — message from a remote agent peer named 'laptop'.]\n\nCan you book the table?\n[end of the message from A2A peer 'laptop' · abc]";

function hub(inbox: any[], sent: any[] = [], answer: (url: string, body: any) => any = () => ({ status: 200, body: {} })) {
  const calls: { url: string; method: string; body: any }[] = [];
  const state = { inbox };
  global.fetch = vi.fn(async (url: any, init: any = {}) => {
    const u = String(url), method = init.method || 'GET', body = init.body ? JSON.parse(init.body) : null;
    calls.push({ url: u, method, body });
    const out = u === '/api/a2a/inbox' ? { status: 200, body: { inbox: state.inbox } }
      : u === '/api/a2a/sent' ? { status: 200, body: { sent } } : answer(u, body);
    return { ok: out.status < 400, status: out.status, json: async () => out.body, text: async () => JSON.stringify(out.body) } as any;
  });
  return { calls, state };
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('tasks from other agents', () => {
  it('shows the whole task, and lets the owner take it and send an answer of their own', async () => {
    const { calls, state } = hub([{ id: 't-1', peer_id: 'laptop', view: VIEW, outcome: { state: 'waiting' } }], [], (url) => {
      if (url.endsWith('/take')) state.inbox = [{ id: 't-1', peer_id: 'laptop', view: VIEW, outcome: { state: 'working' }, taken: 'session_9', draft: 'Booked for eight.' }];
      if (url.endsWith('/answer')) state.inbox = [{ id: 't-1', peer_id: 'laptop', view: VIEW, outcome: { state: 'done', text: 'Eight.' }, taken: 'session_9' }];
      return { status: 200, body: { ok: true } };
    });
    render(<A2AInboxPanel />);
    await screen.findByText('waits for you');
    fireEvent.click(screen.getByTitle('show the whole task'));
    expect(screen.getAllByText('Can you book the table?')).toHaveLength(2);
    expect(screen.queryByText(/end of the message/)).toBeNull();
    fireEvent.click(screen.getByText('answer it myself'));
    const field = await screen.findByLabelText('Answer to laptop') as HTMLTextAreaElement;
    expect(field.value).toBe('Booked for eight.');
    expect(screen.queryByText('✓')).toBeNull();
    fireEvent.change(field, { target: { value: 'Eight.' } });
    fireEvent.click(screen.getByText('send this answer'));
    await screen.findByText(/the peer has not asked yet/);
    expect(calls.filter((c) => c.method === 'POST')).toEqual([
      { url: '/api/a2a/inbox/t-1/take', method: 'POST', body: {} }, { url: '/api/a2a/inbox/t-1/answer', method: 'POST', body: { text: 'Eight.' } }]);
  });

  it('says why an agent failed, lets it try again, and stops one that is answering', async () => {
    const { calls } = hub([{ id: 'a', peer_id: 'one', view: VIEW, outcome: { state: 'failed', why: 'The hub stopped while the agent was answering.' } },
      { id: 'b', peer_id: 'two', view: VIEW, outcome: { state: 'working' } }], [],
    (url) => (url.endsWith('/a/decide') ? { status: 404, body: { error: 'task not found or already decided' } } : { status: 200, body: {} }));
    render(<A2AInboxPanel />);
    await screen.findByText(/failed · The hub stopped/);
    fireEvent.click(screen.getByTitle('let an agent try again'));
    await screen.findByText('refused · it was decided already');
    fireEvent.click(screen.getByText('stop'));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/a2a/inbox/b/stop')).toBe(true));
  });

  it('lists the tasks given to another Nerva, with its answer, and withdraws one', async () => {
    const row = { peer: 'Home', context_id: 'ctx-1', sent_at: 1_760_000_000 };
    const { calls } = hub([], [{ ...row, key: 'k1', text: 'What do I pack?', state: 'done', reply: 'Umbrellas.' },
      { ...row, key: 'k2', text: 'And shoes?', state: 'sending' }]);
    render(<A2AInboxPanel />);
    fireEvent.click(await screen.findByText('What do I pack?'));
    expect(screen.getByText('Umbrellas.')).toBeTruthy();
    fireEvent.click(screen.getByText('cancel'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/a2a/sent/k2')).toBe(true));
    fireEvent.click(screen.getByText('remove'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/a2a/sent/k1')).toBe(true));
  });

  it('asks a peer directly, and sets where a peer is told the outcome', async () => {
    const peers = [{ peer_id: 'home', name: 'Home', outbound: { url: 'http://192.168.1.10:8090' } }, { peer_id: 'bot' }];
    const { calls } = hub([], [], (url) => (url === '/api/a2a/peers' ? { status: 200, body: { peers } }
      : url.endsWith('/home/ask') ? { status: 409, body: { reason: 'estop_engaged' } } : { status: 200, body: { ok: true } }));
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue(' Umbrella today? ');
    render(<A2AInboxPanel />);
    fireEvent.click(await screen.findByText('outbound peers'));
    fireEvent.click(await screen.findByText('ask…'));                 // only the one that can be asked has it
    await screen.findByText(/^refused · /);
    expect(calls.find((c) => c.url === '/api/a2a/peers/home/ask')!.body).toEqual({ text: 'Umbrella today?' });
    prompt.mockReturnValue('http://192.168.1.20:8090/api/a2a/task/answer');
    fireEvent.click(screen.getAllByText('tell it at…')[1]);
    await screen.findByText('bot is told by itself now');
    expect(calls.find((c) => c.url === '/api/a2a/peers/bot/callback')!.body).toEqual({ url: 'http://192.168.1.20:8090/api/a2a/task/answer', allow_lan: true });
  });

  it('makes a peer another Nerva by the id this hub has there', async () => {
    const { calls } = hub([], [], () => ({ status: 200, body: { peers: [], ok: true } }));
    render(<A2AInboxPanel />);
    fireEvent.click(await screen.findByText('outbound peers'));
    const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    type('peer id', 'home'); type('peer outbound url', 'http://192.168.1.10:8090'); type("this hub's id there", 'laptop'); type('peer bearer token', 'shared');
    fireEvent.click(screen.getByText('save outbound'));
    await screen.findByText(/outbound configured · home/);
    expect(calls.find((c) => c.method === 'PUT')!.body).toMatchObject({ known_as: 'laptop', token: 'shared' });
  });
});
