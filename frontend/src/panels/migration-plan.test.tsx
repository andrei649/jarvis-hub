// @ts-nocheck
/* H642 — the page shows the whole plan with what stays behind, sends back only what is ticked with
   the plan it was read in, says what the hub refused, and takes an import back. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MigrationPanel } from './migration-plan';

const line = (id, section, name, more = {}) => ({ id, section, source: 'claude-code', name, status: 'new', selectable: true, reason: '', details: [], left_behind: [], flags: [], ...more });
const PLAN = {
  plan: 'a'.repeat(64), home: '/home/owner', max_cards: 50, sources: [{ id: 'claude-code', label: 'Claude Code', root: '/home/owner/.claude' }],
  sections: [{ id: 'skills', next: 'Waits for your review.' }, { id: 'mcp', next: 'Is saved and not connected.' }, { id: 'permissions', next: 'Becomes a card.' }, { id: 'tokens', next: 'Is copied.' }],
  items: [
    line('s1', 'skills', 'tidy-notes'),
    line('s2', 'skills', 'odd-one', { flags: ['ignore_previous'] }),
    line('m1', 'mcp', 'notes', { details: ['Runs notes-server --port 9'], left_behind: ['the value of env.NOTES_KEY'] }),
    line('p1', 'permissions', 'Bash(git:*)', { status: 'left_out', selectable: false, reason: 'it would also let through what `Bash(git push:*)` stops there' }),
    line('t1', 'tokens', 'SAMPLE_API_KEY', { details: ['21 characters, not shown'] }),
  ],
};
const RUN = {
  ok: true, id: '20261224T100000Z-0a1b2c3d', started_at: '2026-12-24T10:00:00+00:00', sources: ['claude-code'], chosen: 2, undoable: true,
  items: [
    { id: 's1', section: 'skills', source: 'claude-code', name: 'tidy-notes', state: 'done', reason: '', now: 'waits for your review' },
    { id: 'm1', section: 'mcp', source: 'claude-code', name: 'notes', state: 'done', reason: '', now: 'not connected, waits for you in MCP servers' },
  ],
};

function hub(answers = {}) {
  let runs = [];
  const fn = vi.fn(async (url, init) => {
    const path = String(url).replace('/api/admin/migration', '');
    const reply = answers[path] ?? { '/sources': { home: '/home/owner', sources: PLAN.sources }, '/runs': { runs, total: runs.length }, '/plan': PLAN, '/apply': RUN }[path] ?? {};
    if (path === '/apply' && !reply.__status) runs = [reply];
    if (path.endsWith('/undo')) runs = [reply];
    return reply.__status ? { ok: false, status: reply.__status, json: async () => reply.body } : { ok: true, status: 200, json: async () => reply };
  });
  global.fetch = fn;
  return fn;
}
const posts = (fn, path) => fn.mock.calls.filter(([url, init]) => String(url).endsWith(path) && init?.method === 'POST').map(([, init]) => JSON.parse(init.body));
const box = (name) => screen.getByRole('checkbox', { name });
const read = async () => fireEvent.click(await screen.findByRole('button', { name: 'Read the plan' }));
const bring = async () => {
  fireEvent.click(await screen.findByRole('button', { name: /^Bring over/ }));
  fireEvent.click(screen.getByRole('button', { name: /bring them over/ }));
};

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } vi.restoreAllMocks(); });

describe('MigrationPanel', () => {
  it('shows every line with what stays behind, and ticks no key and no suspicious text for the owner', async () => {
    const fn = hub();
    render(<MigrationPanel />);
    await read();
    const servers = await screen.findByRole('region', { name: 'MCP servers' });
    expect(servers.textContent).toContain('Is saved and not connected.');
    expect(servers.textContent).toContain('Runs notes-server --port 9');
    expect(servers.textContent).toContain('Stays behind: the value of env.NOTES_KEY');
    expect(box('tidy-notes, from Claude Code').checked).toBe(true);
    expect(box('SAMPLE_API_KEY, from Claude Code').checked).toBe(false);
    expect(box('odd-one, from Claude Code').checked).toBe(false);
    expect(screen.getByRole('region', { name: 'Skills' }).textContent).toContain('looks like an order to an assistant (ignore_previous)');
    const denied = screen.getByRole('region', { name: 'Permissions' });
    expect(within(denied).queryByRole('checkbox')).toBeNull();
    expect(denied.textContent).toContain('it would also let through what `Bash(git push:*)` stops there');
    expect(posts(fn, '/apply')).toEqual([]);
  });

  it('sends the ticked lines with the plan they were read in, and points to where they are approved', async () => {
    const fn = hub();
    render(<MigrationPanel />);
    await read();
    await screen.findByRole('region', { name: 'Skills' });
    fireEvent.click(box('odd-one, from Claude Code'));
    fireEvent.click(box('odd-one, from Claude Code'));
    await bring();
    await screen.findByText(/2 brought over\. Nothing of it is in use until you approve it\./);
    expect(posts(fn, '/apply')).toEqual([{ plan: PLAN.plan, ids: ['s1', 'm1'] }]);
    const made = await screen.findByRole('region', { name: /^Import of/ });
    expect(made.textContent).toContain('not connected, waits for you in MCP servers');
    expect(within(made).getAllByRole('button').map((b) => b.textContent)).toEqual(['Undo this import', 'Pending skills', 'MCP servers']);
    expect(screen.queryByRole('region', { name: 'Skills' })).toBeNull();
  });

  it('says the reason the hub gave and drops a plan that is out of date', async () => {
    hub({ '/apply': { __status: 409, body: { error: 'plan_changed', message: 'Something changed since you read this plan.' } } });
    render(<MigrationPanel />);
    await read();
    await bring();
    expect((await screen.findByRole('alert')).textContent).toBe('Something changed since you read this plan.');
    expect(screen.queryByRole('region', { name: 'Skills' })).toBeNull();
  });

  it('undoes an import and says what stayed', async () => {
    const after = { ...RUN, items: [{ ...RUN.items[0], state: 'kept', reason: 'it was changed since, by you or by a later import, so it stays' }, { ...RUN.items[1], state: 'undone', now: '' }] };
    const fn = hub({ '/runs': undefined, [`/runs/${RUN.id}/undo`]: after });
    render(<MigrationPanel />);
    await read();
    await bring();
    fireEvent.click(await screen.findByRole('button', { name: /^Undo the import of/ }));
    fireEvent.click(screen.getByRole('button', { name: /undo it/ }));
    expect((await screen.findByText(/Undone, except 1/)).getAttribute('role')).toBe('alert');
    await waitFor(() => expect(screen.getByRole('region', { name: /^Import of/ }).textContent).toContain('it was changed since'));
    expect(posts(fn, '/undo')).toEqual([{}]);
  });

  it('says when no assistant is installed, and where it looked', async () => {
    hub({ '/sources': { home: '/home/owner', sources: [] } });
    render(<MigrationPanel />);
    expect((await screen.findByRole('status')).textContent).toContain('/home/owner');
    expect(screen.queryByRole('button', { name: /Read the plan/ })).toBeNull();
  });

  it('names an assistant that is here and is not read, instead of saying that none is installed', async () => {
    const reason = '/home/owner/.claude is a link to /home/owner/dotfiles/claude. Put the folder itself in the place of the link.';
    hub({ '/sources': { home: '/home/owner', sources: [], not_read: [{ id: 'claude-code', label: 'Claude Code', root: '/home/owner/.claude', reason }] } });
    render(<MigrationPanel />);
    expect((await screen.findByText(reason)).closest('span')?.parentElement?.textContent).toContain('Claude Code not read');
    expect(screen.queryByText(/None of them is installed/)).toBeNull();
    expect(screen.queryByRole('button', { name: /Read the plan/ })).toBeNull();
  });
});
