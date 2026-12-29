// @ts-nocheck
/* H197 — the Sub-agents page draws the spawns as a tree, follows a running child and shows the
   files it touched. Rendered through the page's own panel, with only the hub's answers made up. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SubAgentsPanel } from '../gap';
import { budgetLine, buildSpawnTree, fileLine, liveLine } from './subagents-tree';

const ok = (payload) => Promise.resolve({ ok: true, status: 200, json: async () => payload });
const spawn = (id, more = {}) => ({ id, parent: 'jarvis', agent: 'sub', task: `task of ${id}`, status: 'done', created_at: 1000, files_total: 0, delegation_id: `d-${id}`, ...more });
const list = (...spawns) => ({ spawns, stats: { total: spawns.length, active: spawns.filter((s) => s.status === 'running').length, cap: 3, max_depth: 2 } });

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('the sub-agent spawn tree (H197)', () => {
  it('draws children under their parent, their batch and the run they continue', async () => {
    const rows = [
      spawn('one', { batch_id: 'b1', batch_size: 2, status: 'running', live: { type: 'tool', tool: 'file_read', event: 'tool_started', at: 1000 }, live_text: 'The notes say' }),
      spawn('two', { batch_id: 'b1', batch_size: 2, status: 'resumed' }),
      spawn('inner', { parent: 'one' }),
      spawn('again', { resumed_from: 'd-two', batch_id: 'b1', batch_size: 2, status: 'done' }),
      spawn('alone', { status: 'failed', failure: { error: 'timeout', detail: '' } }),
    ];
    global.fetch = vi.fn(() => ok(list(...rows)));
    render(<SubAgentsPanel />);
    const batch = await screen.findByRole('list', { name: 'batch of 2' });
    expect(screen.getByText('batch of 2 · 1 running · 1 resumed')).toBeTruthy();
    expect(within(batch).getByText('one')).toBeTruthy();
    expect(within(batch).queryByText('alone')).toBeNull();
    expect(within(screen.getByRole('list', { name: 'started by one' })).getByText('inner')).toBeTruthy();
    expect(within(screen.getByRole('list', { name: 'started by two' })).getByText('again')).toBeTruthy();
    // The newest stands first, and the running one says what it is doing.
    const top = [...screen.getByRole('list', { name: 'sub-agent tree' }).children];
    expect(top[0].textContent).toContain('alone');
    expect(screen.getByLabelText('what one is doing').textContent).toMatch(/^running file_read · since .* · The notes say$/);
  });

  it('shows a new child after twenty older ones, and the older ones when asked', async () => {
    const rows = Array.from({ length: 25 }, (_, i) => spawn(`old-${i}`));
    rows.unshift(spawn('first-and-still-at-work', { status: 'running' }));
    global.fetch = vi.fn(() => ok(list(...rows)));
    render(<SubAgentsPanel />);
    expect(await screen.findByText('old-24')).toBeTruthy();
    expect(screen.getByText('first-and-still-at-work')).toBeTruthy();
    expect(screen.queryByText('old-0')).toBeNull();
    fireEvent.click(screen.getByText('show 5 older'));
    expect(screen.getByText('old-0')).toBeTruthy();
  });

  it('lists the files of one child, each with what became of the edit', async () => {
    const seen = [];
    global.fetch = vi.fn((url, init = {}) => {
      seen.push([String(url), JSON.stringify(init.headers || {})]);
      return String(url).includes('/transcript') ? ok({ events: [], next: 0, status: 'done', files_more: true, files: [
        { path: '/w/b.txt', op: 'write', state: 'waiting', task_id: 12 },
        { path: '/w/c.txt', op: 'patch', state: 'refused', task_id: 13 },
        { path: '/w/a.txt', op: 'read', state: 'read' }] })
        : ok(list(spawn('one', { files_total: 3 }), spawn('two')));
    });
    render(<SubAgentsPanel />);
    fireEvent.click(await screen.findByText('files · 3'));
    const files = await screen.findByRole('list', { name: 'files of one' });
    expect([...files.children].map((row) => row.textContent)).toEqual([
      '/w/b.txt write #12 · waits for your answer',
      '/w/c.txt edit #13 · you refused it; nothing changed',
      '/w/a.txt read']);
    expect(screen.getByText('it read more files than are listed here')).toBeTruthy();
    expect(seen.filter(([url]) => url.includes('/two/'))).toEqual([]);
  });

  it('says so when the files may not be read', async () => {
    global.fetch = vi.fn((url) => (String(url).includes('/transcript')
      ? Promise.resolve({ ok: false, status: 401, json: async () => ({ detail: 'admin token required' }) }) : ok(list(spawn('one')))));
    render(<SubAgentsPanel />);
    fireEvent.click(await screen.findByText('files · 0'));
    expect((await screen.findByRole('alert')).textContent).toContain('admin token required');
  });

  it('follows the open transcript of a running child until its end, and asks for nothing after it', async () => {
    vi.useFakeTimers();
    const asked = [];
    global.fetch = vi.fn((url) => {
      const u = String(url);
      if (!u.includes('/transcript')) return ok(list(spawn('one', { status: 'running' })));
      asked.push(u.split('after=')[1].split('&')[0]);
      const n = asked.length;
      return ok(n === 1 ? { events: [{ seq: 1, type: 'start' }], next: 1, status: 'running' }
        : n === 2 ? { events: [{ seq: 2, type: 'tool', tool: 'file_read', status: 'ok' }], next: 2, status: 'running' }
          : { events: [{ seq: 3, type: 'end', status: 'done' }], next: 3, status: 'done' });
    });
    const tick = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    render(<SubAgentsPanel />);
    await tick(0);
    fireEvent.click(screen.getByText('transcript'));
    await tick(0);
    expect(screen.getByText('transcript · 1 event(s) · following')).toBeTruthy();
    await tick(2000);
    expect(screen.getByText('tool · file_read · ok')).toBeTruthy();
    await tick(2000);
    expect(screen.getByText('transcript · 3 event(s)')).toBeTruthy();
    await tick(10_000);
    expect(asked).toEqual(['0', '1', '2']);
  });

  it('keeps what the last action answered while it follows a transcript', async () => {
    vi.useFakeTimers();
    let n = 0;
    global.fetch = vi.fn((url, init = {}) => {
      if (init.method === 'POST') return Promise.resolve({ ok: false, status: 409, json: async () => ({ ok: false, reason: 'spawn_paused' }) });
      return String(url).includes('/transcript') ? ok({ events: [{ seq: ++n, type: 'turn' }], next: n, status: 'running' })
        : ok(list(spawn('one', { status: 'running', stalled: true, can_resume: true })));
    });
    const tick = (ms) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    render(<SubAgentsPanel />);
    await tick(0);
    fireEvent.click(screen.getByText('transcript'));
    await tick(0);
    fireEvent.click(screen.getByText('stop and go on once'));
    await tick(0);
    await tick(4000);
    expect(n).toBeGreaterThan(1);
    expect(screen.getByText(/^refused · .*spawn_paused/)).toBeTruthy();
  });

  it('shows the files of a job of an earlier start of the hub', async () => {
    global.fetch = vi.fn((url) => ok(String(url).includes('history') ? { items: [{ delegation_id: 'd1', agent: 'sub', goal: 'g', status: 'done', created_at: 1 }, { delegation_id: 'd0', agent: 'sub', goal: 'h', status: 'done', created_at: 0 }] }
      : String(url).includes('/d0/transcript') ? { events: [], next: 0, status: 'done', files: [], files_more: false, files_unknown: true }
      : String(url).includes('/d1/transcript') ? { events: [], next: 0, status: 'done', files: [{ path: '/w/a.txt', op: 'read', state: 'read' }], files_more: false } : list()));
    render(<SubAgentsPanel />);
    fireEvent.click(await screen.findByText('show retained jobs'));
    const [first, older] = await screen.findAllByText('files');
    fireEvent.click(first);
    expect((await screen.findByRole('list', { name: 'files of d1' })).textContent).toBe('/w/a.txt read');
    fireEvent.click(older);
    expect(await screen.findByText('no list of its files was kept')).toBeTruthy();
  });

  it('ends on a list that names itself in a circle', () => {
    const tree = buildSpawnTree([spawn('a', { parent: 'b' }), spawn('b', { parent: 'a' }), spawn('c', { parent: 'c' })]);
    const names = (nodes) => nodes.flatMap((n) => [n.key, ...names(n.children)]);
    expect(names(tree).sort()).toEqual(['a', 'b', 'c']);
  });

  it('has words for each state', () => {
    expect(liveLine({ live: { type: 'tool', tool: 'x', event: 'tool_failed', status: 'timeout' } })).toBe('asking its model, after x (timeout)');
    expect(liveLine({})).toBe('asking its model');
    expect(fileLine({ op: 'folder', state: 'unsure' })).toBe('folder changed by a command · may have changed');
    expect(fileLine({ op: 'worktree', state: 'changed' })).toBe('changed in its own worktree');
  });
});

describe('limits, stalls and going on once (H608)', () => {
  const limits = { timeout_seconds: 300, max_turns: 8, max_cost_usd: 0.05 };
  const used = { turns: 2, model_calls: 3, input_tokens: 1200, output_tokens: 34, cost_usd: 0.0012, spent_usd: 0.0213, complete: true };
  const post = (calls) => (url, init = {}) => {
    if ((init.method || 'GET') !== 'POST') return null;
    calls.push([String(url), JSON.parse(init.body)]);
    return ok({ ok: true, id: 'sub-9', status: 'done', original_delegation_id: 'd-one' });
  };

  it('shows what a child used of its limits, and that it is stalled', async () => {
    const at = Date.now() / 1000 - 34;
    global.fetch = vi.fn(() => ok(list(spawn('one', { status: 'running', created_at: at, stalled: true, can_resume: true, limits, used,
      live: { type: 'stalled', at } }))));
    render(<SubAgentsPanel />);
    expect(await screen.findByText('stalled')).toBeTruthy();
    expect(screen.getByLabelText('what one has used').textContent).toMatch(/^3[4-9] s of 5 min · 2 of 8 model turns · 1,234 tokens · \$0\.02 of \$0\.05$/);
    expect(screen.getByLabelText('what one is doing').textContent).toMatch(/^shows no activity/);
  });

  it('stops a stalled child and lets it go on in one step, and a finished one with resume once', async () => {
    const calls = [], send = post(calls);
    const rows = [spawn('one', { status: 'running', stalled: true, can_resume: true }), spawn('two', { status: 'failed', can_resume: true, failure: { error: 'timeout', detail: 'too long' } }),
      spawn('three', { status: 'failed', can_resume: false, resumed_by: 'four' })];
    global.fetch = vi.fn((url, init) => send(url, init) || ok(list(...rows)));
    render(<SubAgentsPanel />);
    fireEvent.click(await screen.findByText('stop and go on once'));
    await waitFor(() => expect(screen.getByText('one goes on as sub-9')).toBeTruthy());
    fireEvent.click(screen.getByText('resume once'));
    await waitFor(() => expect(calls.map(([url]) => url)).toEqual(['/api/subagents/one/resume', '/api/subagents/two/resume']));
    expect(screen.getByText('it went on once, as four')).toBeTruthy();
    expect(global.fetch.mock.calls.some(([url]) => String(url).includes('history'))).toBe(false);
  });

  it('sends only the limits that were written, with one task and with a batch', async () => {
    const calls = [], send = post(calls);
    global.fetch = vi.fn((url, init) => send(url, init) || ok(list()));
    render(<SubAgentsPanel />);
    fireEvent.change(await screen.findByPlaceholderText('task for the sub-agent'), { target: { value: 'a' } });
    fireEvent.change(screen.getByLabelText('limit in model turns'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('limit in dollars'), { target: { value: '0.05' } });
    fireEvent.click(screen.getByTitle(/^spawn/));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0][1]).toEqual({ task: 'a', agent: '', limits: { max_turns: 3, max_cost_usd: 0.05 } });
    await screen.findByText(/spawned sub-9/);
    fireEvent.change(screen.getByPlaceholderText(/batch: one task per line/), { target: { value: 'b' } });
    fireEvent.click(screen.getByTitle(/run these tasks as a batch/));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1][1]).toEqual({ tasks: [{ task: 'b', agent: '', limits: { max_turns: 3, max_cost_usd: 0.05 } }] });
  });

  it('says which limit the hub cannot use, and why a child was stopped', async () => {
    let answer = { ok: false, reason: 'invalid_limits', detail: 'max_turns is a whole number from 1 to 32' };
    global.fetch = vi.fn((url, init = {}) => (init.method === 'POST' ? Promise.resolve({ ok: false, status: 422, json: async () => answer }) : ok(list())));
    render(<SubAgentsPanel />);
    fireEvent.change(await screen.findByPlaceholderText('task for the sub-agent'), { target: { value: 'a' } });
    fireEvent.click(screen.getByTitle(/^spawn/));
    expect(await screen.findByText('refused · max_turns is a whole number from 1 to 32')).toBeTruthy();
    answer = { ok: false, id: 's', status: 'failed', result: { error: 'budget_cost', detail: 'its next request could cost up to $0.06' } };
    fireEvent.click(screen.getByTitle(/^spawn/));
    expect(await screen.findByText('failed · its next request could cost up to $0.06')).toBeTruthy();
  });

  it('offers a cut-short job of an earlier start of the hub once', async () => {
    const calls = [], send = post(calls);
    const items = [{ delegation_id: 'd1', agent: 'sub', goal: 'g', status: 'failed', created_at: 1, interrupted: 'timeout' },
      { delegation_id: 'd2', agent: 'sub', goal: 'h', status: 'failed', created_at: 1, continued_by: 'd3' }, { delegation_id: 'd4', agent: 'sub', goal: 'i', status: 'failed', created_at: 1 }];
    global.fetch = vi.fn((url, init) => send(url, init) || ok(String(url).includes('history') ? { items } : list()));
    render(<SubAgentsPanel />);
    fireEvent.click(await screen.findByText('show retained jobs'));
    expect(await screen.findByText(/stopped at its time limit\./)).toBeTruthy();
    expect(screen.getByText('cut short · it went on once, as d3')).toBeTruthy();
    expect(screen.getAllByText('resume once')).toHaveLength(1);
    fireEvent.click(screen.getByText('resume once'));
    await waitFor(() => expect(calls.map(([url]) => url)).toEqual(['/api/subagents/d1/resume']));
  });

  it('says when a provider did not report everything', () => {
    expect(budgetLine({ status: 'done', created_at: 1, finished_at: 3, limits: { timeout_seconds: 300 }, used: { ...used, turns: 0, complete: false } }))
      .toBe('2 s of 5 min · 3 model calls · 1,234 tokens · $0.0012 · not all of it was reported');
    expect(budgetLine({ status: 'done', limits: null })).toBe('');
  });
});
