// @ts-nocheck
/* Safe Comms v0 — live channel inbox rows can queue governed replies through
   /api/channels/inbox/{thread_id}/reply. Seed-only rows remain covered by
   disabled-controls.test.tsx. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { CommsMode } from '../modes3';
import { useLiveModes } from '../api/live';
import { V2 } from '../data';

const t = V2.I18N.en;

describe('CommsMode — live channel inbox reply transport', () => {
  let original;

  beforeEach(() => {
    original = V2.COMMS;
    V2.COMMS = {
      ...original,
      threads: [{
        id: 'telegram:abc',
        thread_id: 'telegram:abc',
        channel: 'telegram',
        from: 'Andrei',
        agent: 'veronica',
        subj: 'Telegram thread',
        preview: 'ping',
        ts: 'live',
        unread: true,
        dir: 'in',
        replyable: true,
      }],
      channels: [{ id: 'telegram', label: 'Telegram', count: 1 }],
    };
    global.fetch = vi.fn((url, init) => {
      const path = String(url);
      if (/^\/api\/channels\/inbox\/(telegram|web)%3Aabc\/reply$/.test(path) && init?.method === 'POST') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ ok: true, queued: true, task_id: 7 }) });
      }
      return Promise.reject(new Error('unexpected fetch: ' + path));
    }) as any;
  });

  afterEach(() => {
    V2.COMMS = original;
  });

  it.each(['telegram', 'web'])('posts a governed reply draft for a live %s thread', async (channel) => {
    Object.assign(V2.COMMS.threads[0], { id: `${channel}:abc`, thread_id: `${channel}:abc`, channel });
    V2.COMMS.channels = [{ id: channel, label: channel, count: 1 }];
    render(<CommsMode t={t} />);
    fireEvent.change(screen.getByPlaceholderText(/write a governed reply/i), {
      target: { value: 'pong' },
    });
    fireEvent.click(screen.getByText('Queue reply'));

    await waitFor(() => expect(global.fetch).toHaveBeenCalledWith(
      `/api/channels/inbox/${channel}%3Aabc/reply`,
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ text: 'pong', agent: 'veronica', source: 'hud.comms' }),
      }),
    ));
    expect(await screen.findByText(/queued for approval/i)).toBeTruthy();
  });
});

/* The list row carries a 240-character preview; the reader asks GET /api/channels/inbox/{id}
   for the messages themselves, so nobody answers a message they could only half read. */
describe('CommsMode — the whole message and the earlier replies are readable before answering', () => {
  const LONG = `Start of the message. ${'lorem ipsum '.repeat(47)}LAST WORDS`;
  let original;
  let threads;      // thread id -> { thread, messages } | a Promise of one | { status, body }
  let asked;

  const row = (over = {}) => ({
    id: 'telegram:abc', thread_id: 'telegram:abc', channel: 'telegram', from: 'Sam', agent: 'veronica',
    subj: 'telegram thread', preview: LONG.slice(0, 240), ts: '09:12', unread: true, dir: 'in',
    replyable: true, newest_id: 'm3', ...over,
  });
  const message = (id, direction, text, over = {}) => ({ id, direction, text, sender: 'Sam', ts: 1000, ...over });
  const show = (rows) => {
    V2.COMMS = { ...original, threads: rows, channels: [{ id: 'telegram', label: 'Telegram', count: rows.length }] };
  };

  beforeEach(() => {
    original = V2.COMMS;
    asked = [];
    threads = {
      'telegram:abc': { thread: { count: 3 }, messages: [
        message('m1', 'in', 'Are you free on Friday?'),
        message('m2', 'out', 'Friday works.', { sender: 'jarvis' }),
        message('m3', 'in', LONG),
      ] },
    };
    show([row()]);
    global.fetch = vi.fn(async (url) => {
      const m = /^\/api\/channels\/inbox\/([^/?]+)\?limit=200$/.exec(String(url));
      if (!m) throw new Error('unexpected fetch: ' + url);
      const id = decodeURIComponent(m[1]);
      asked.push(id);
      const answer = await threads[id];
      const status = answer.status || 200;
      return { ok: status < 400, status, json: async () => answer.body || answer };
    }) as any;
  });

  afterEach(() => { V2.COMMS = original; });

  it('shows all 600 characters of a live message, and what was said before it, above the reply box', async () => {
    expect(LONG.length).toBeGreaterThanOrEqual(596);
    render(<CommsMode t={t} />);
    const talk = await screen.findByRole('region', { name: 'conversation with Sam' });
    const said = within(talk).getAllByRole('article').map((a) => a.textContent);
    expect(said).toHaveLength(3);
    expect(said[0]).toMatch(/^Sam.*Are you free on Friday\?$/);
    expect(said[1]).toMatch(/^Nerva.*Friday works\.$/);
    expect(within(talk).getByText(LONG)).toBeTruthy();
    const box = screen.getByPlaceholderText(/write a governed reply/i);
    expect(talk.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('opens another thread on click, and a slow answer for the first never lands in it', async () => {
    let land;
    threads['telegram:abc'] = new Promise((resolve) => { land = resolve; });
    threads['telegram:def'] = { thread: { count: 1 }, messages: [message('d1', 'in', 'Message from Kim')] };
    show([row(), row({ id: 'telegram:def', thread_id: 'telegram:def', from: 'Kim', preview: 'Message', newest_id: 'd1' })]);
    render(<CommsMode t={t} />);
    fireEvent.click(screen.getByText('Kim'));
    expect(await screen.findByText('Message from Kim')).toBeTruthy();
    await act(async () => { land({ thread: { count: 1 }, messages: [message('m3', 'in', LONG)] }); });
    expect(screen.queryByText(LONG)).toBeNull();
    expect(screen.getByText('Message from Kim')).toBeTruthy();
  });

  it('reads the thread again when a new message arrives, and keeps the reply being typed', async () => {
    const view = render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    fireEvent.change(screen.getByPlaceholderText(/write a governed reply/i), { target: { value: 'half a' } });
    threads['telegram:abc'] = { thread: { count: 4 }, messages: [message('m4', 'in', 'One more thing')] };
    show([row({ newest_id: 'm4', preview: 'One more thing' })]);
    view.rerender(<CommsMode t={{ ...t }} />);
    expect(await screen.findByText('One more thing')).toBeTruthy();
    expect(asked).toEqual(['telegram:abc', 'telegram:abc']);
    expect((screen.getByPlaceholderText(/write a governed reply/i) as HTMLTextAreaElement).value).toBe('half a');
    view.rerender(<CommsMode t={{ ...t }} />);       // nothing new: no further read
    await act(async () => { await Promise.resolve(); });
    expect(asked).toHaveLength(2);
  });

  it('says that only the start is shown, and why, when the thread cannot be read; retry reads it', async () => {
    const whole = threads['telegram:abc'];
    threads['telegram:abc'] = { status: 404, body: { error: 'thread not found' } };
    render(<CommsMode t={t} />);
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/only the start of the last message is shown.*thread not found/i);
    expect(screen.getByText(LONG.slice(0, 240).trim())).toBeTruthy();
    threads['telegram:abc'] = whole;
    fireEvent.click(screen.getByText('Read again'));
    expect(await screen.findByText(LONG)).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('reads the thread again when Nerva answers by itself, which leaves the last message what it was', async () => {
    const view = render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    threads['telegram:abc'] = { thread: { count: 4 }, messages: [...threads['telegram:abc'].messages,
      message('m4', 'out', 'Saturday, then.', { sender: 'jarvis', automatic: true, reply_to: 'm3' })] };
    show([row({ newest_id: 'm4' })]);
    view.rerender(<CommsMode t={{ ...t }} />);
    expect((await screen.findByText('Saturday, then.')).closest('article').textContent).toMatch(/^Nerva/);
  });

  it('names the sender of a message by the message, not by the row in the list', async () => {
    show([row({ from: 'jarvis' })]);
    render(<CommsMode t={t} />);
    const question = await screen.findByText('Are you free on Friday?');
    expect(question.closest('article').textContent).toMatch(/^Sam · /);
    expect(screen.getByText('Friday works.').closest('article').textContent).toMatch(/^Nerva · /);
  });

  it('says so when an answer may not have arrived, or may be missing', async () => {
    const view = render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    expect(screen.queryByText(/may not have arrived|may be missing/i)).toBeNull();
    threads['telegram:abc'] = { thread: { count: 2 }, messages: [
      message('m1', 'in', 'An old question', { answers_kept: false }),
      message('m2', 'out', 'Friday works.', { automatic: true, unconfirmed: true }),
    ] };
    show([row({ newest_id: 'm2' })]);
    view.rerender(<CommsMode t={{ ...t }} />);
    const doubt = await screen.findByText(/may not have arrived/i);
    expect(doubt.closest('article').textContent).toContain('Friday works.');
    expect(screen.getByText(/an answer to them may be missing/i)).toBeTruthy();
  });

  it('says what a hook of the owner made of a message, and shows both texts of a changed one', async () => {
    const view = render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    threads['telegram:abc'] = { thread: { count: 3 }, messages: [
      message('m1', 'in', 'Buy a boat', { hook: { did: 'dropped', by: 'sieve', text: '' } }),
      message('m2', 'in', 'Buna', { hook: { did: 'rewritten', by: 'translator', text: 'Hello' } }),
      message('m4', 'in', 'Good night', { hook: { did: 'failed', by: '', text: '' } }),
    ] };
    show([row({ newest_id: 'm4' })]);
    view.rerender(<CommsMode t={{ ...t }} />);
    const dropped = await screen.findByText('Your hook “sieve” dropped this message: Nerva did not read it.');
    expect(dropped.closest('article').textContent).toContain('Buy a boat');
    expect(screen.getByText('Your hook “translator” changed this message. Nerva read: Hello').closest('article').textContent).toContain('Buna');
    expect(screen.getByText('A hook of yours could not check this message, so Nerva did not read it.')).toBeTruthy();
  });

  it('says what is not in the thread, and in a group that it holds one sender only', async () => {
    const view = render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    const missing = screen.getByText(/^Not listed: /).textContent;
    expect(missing).toMatch(/approval requests with buttons/);
    expect(missing).toMatch(/the reason asked for and given after a refusal/);
    expect(missing).toMatch(/answers given by pressing a button/);
    expect(missing).toMatch(/a picture, a place or a file sent without words that Nerva could not read/);
    expect(missing).toMatch(/a \/deny that was not accepted, a pairing link/);
    expect(missing).toMatch(/an answer that was stopped while it was being written/);
    expect(missing).toMatch(/Nerva's short reply to some of these is listed on its own/);
    expect(missing).toMatch(/messages Nerva did not take because too many came at once/);
    expect(screen.queryByText(/in a group/i)).toBeNull();
    threads['telegram:abc'].thread = { count: 3, reply: { chat_id: -100 } };
    show([row({ newest_id: 'm9' })]);
    view.rerender(<CommsMode t={{ ...t }} />);
    expect(await screen.findByText(/written in a group: only what this sender wrote and the answers to it are listed/i)).toBeTruthy();
  });

  it('says so when a message was cut on arrival, or when older messages are not listed', async () => {
    threads['telegram:abc'] = { thread: { count: 230 }, messages: [message('m3', 'in', LONG, { truncated: true })] };
    render(<CommsMode t={t} />);
    await screen.findByText(LONG);
    expect(screen.getByText(/the end of this message was not kept/i)).toBeTruthy();
    expect(screen.getByText(/the last 1 of 230 messages/i)).toBeTruthy();
  });

  it('shows text from outside as text, never as markup', async () => {
    threads['telegram:abc'] = { thread: { count: 1 }, messages: [message('m3', 'in', '<img src=x onerror=alert(1)>\nline two')] };
    const { container } = render(<CommsMode t={t} />);
    const talk = await screen.findByRole('region', { name: 'conversation with Sam' });
    expect(talk.textContent).toContain('<img src=x onerror=alert(1)>\nline two');
    expect(container.querySelector('img')).toBeNull();
  });

  it('opens the thread the hub lists, from the hub rows themselves', async () => {
    const thread = { thread_id: 'telegram:abc', channel: 'telegram', from: 'Sam', preview: LONG.slice(0, 240),
      ts: 1000, count: 3, unread: true, last_message_id: 'm3', newest_id: 'm4' };
    const inbox = global.fetch;
    global.fetch = vi.fn((url) => {
      if (String(url) === '/api/channels/inbox') {
        return Promise.resolve({ ok: true, status: 200, json: async () => ({ threads: [thread] }) });
      }
      if (String(url).startsWith('/api/channels/inbox/')) return inbox(url);
      return Promise.reject(new Error('offline'));
    }) as any;
    show([]);
    const Page = () => { useLiveModes(); return <CommsMode t={t} />; };
    render(<Page />);
    expect(await screen.findByText(LONG)).toBeTruthy();
    expect(V2.COMMS.threads[0].newest_id).toBe('m4');
  });
});
