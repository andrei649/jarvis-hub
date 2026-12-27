// @ts-nocheck
/* H197 — the Sub-agents page draws the spawns as a tree, follows a running child and shows the
   files it touched. Rendered through the page's own panel, with only the hub's answers made up. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SubAgentsPanel } from '../gap';
import { buildSpawnTree, fileLine, liveLine } from './subagents-tree';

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
