// @ts-nocheck
/* H346 — the Skill History panel lists every recorded change to an installed skill, shows
   what undoing one would do, and undoes it only for the state it showed. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SkillHistoryPanel } from '../gap';

const ID = 'a'.repeat(32);
const SNAP = 'b'.repeat(32);
const CURRENT = 'c'.repeat(64);

const history = {
  total: 2, chain: { ok: true, lines: 4, broken: 0, unreadable: 0, missing: 0, unconfirmed: 0, audit_read: true },
  entries: [
    { id: ID, at: '2026-12-23T10:00:00+00:00', type: 'mutation', operation: 'patch', actor: 'owner', status: 'applied', skill: 'notes', folder: 'notes' },
    { id: SNAP, at: '2026-12-23T09:00:00+00:00', type: 'snapshot', operation: 'before_curator_pass', actor: 'curator', status: 'applied', skills: 12 },
  ],
};
const detail = {
  restorable: true, reason: '', current: CURRENT, later_changes: 2,
  skills: [{ folder: 'notes', removes_skill: false, needs_review: true, changes: [{ path: 'SKILL.md', change: 'changed' }] }],
};

function serve({ list = history, one = detail, restore = [200, { ok: true, skills: [] }] } = {}) {
  const fn = vi.fn((url, init) => {
    const u = String(url);
    const [status, body] = u.endsWith('/restore') ? restore
      : u.includes(`/api/skills/ledger/`) ? [200, one]
        : u.includes('/api/skills/ledger') ? [200, list]
          : [200, { enabled: false, events: [], stats: { total: 0, by_action: {} } }];
    return Promise.resolve({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body), clone() { return this; }, headers: new Headers() });
  });
  global.fetch = fn;
  return fn;
}
const restores = (fn) => fn.mock.calls.filter(([u]) => String(u).endsWith('/restore'));

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('the skill ledger in Skill History', () => {
  it('lists changes and snapshots, and sends back the state it showed after a second press', async () => {
    const fn = serve();
    render(<SkillHistoryPanel />);
    await screen.findByText('notes');
    expect(screen.getByText('whole folder · 12 skills')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'review undoing patch of notes' }));
    await screen.findByText('changed SKILL.md');
    expect(screen.getByText(/comes back waiting for your review/)).toBeTruthy();
    expect(screen.getByText(/2 later change\(s\) are undone with it/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'undo this change' }));
    expect(restores(fn)).toHaveLength(0);
    fireEvent.click(await screen.findByRole('button', { name: /undo it/ }));
    await waitFor(() => expect(restores(fn)).toHaveLength(1));
    expect(JSON.parse(restores(fn)[0][1].body)).toEqual({ expected_current: CURRENT });
    await screen.findByText(/^Undone\./);
  });

  it('says why a change cannot be undone and offers no button', async () => {
    serve({ one: { ...detail, restorable: false, reason: 'bytes_missing', skills: [] } });
    render(<SkillHistoryPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'review undoing patch of notes' }));
    await screen.findByText(/the stored copy is gone/);
    expect(screen.queryByRole('button', { name: 'undo this change' })).toBeNull();
  });

  it('shows the refusal when the skill changed meanwhile and reads it again', async () => {
    const fn = serve({ restore: [409, { error: 'the change was not undone', reason: 'changed_since_review', ok: false }] });
    render(<SkillHistoryPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'review undoing patch of notes' }));
    fireEvent.click(await screen.findByRole('button', { name: 'undo this change' }));
    fireEvent.click(await screen.findByRole('button', { name: /undo it/ }));
    await screen.findByText(/Not undone: the skill changed since this was read/);
    expect(fn.mock.calls.filter(([u]) => String(u).endsWith(`/api/skills/ledger/${ID}`))).toHaveLength(2);
  });

  it('says how many lines the audit log has no row for, marks their entries, and says nothing when it has all', async () => {
    const [patch, snap] = history.entries;
    serve({
      list: { ...history, entries: [{ ...patch, confirmed: false }, { ...snap, confirmed: true }], chain: { ...history.chain, unconfirmed: 3 } },
      one: { ...detail, entry: { confirmed: false } },
    });
    const { unmount } = render(<SkillHistoryPanel />);
    await screen.findByText(/has no row for 3 lines/);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getAllByText('unconfirmed')).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'review undoing patch of notes' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/does not confirm this entry/);
    unmount();
    serve({ list: { ...history, entries: [{ ...patch, confirmed: false }], chain: { ...history.chain, unconfirmed: 4, audit_read: false } } });
    const unread = render(<SkillHistoryPanel />);
    await screen.findByText(/audit log could not be read/);
    expect(screen.queryByText(/has no row for/)).toBeNull();
    unread.unmount();
    serve();
    render(<SkillHistoryPanel />);
    await screen.findByText('notes');
    expect(screen.queryByText(/has no row for|does not confirm|could not be read/)).toBeNull();
  });

  it('warns when the record is not the one Nerva wrote, and filters by skill', async () => {
    const fn = serve({ list: { ...history, chain: { ...history.chain, ok: false, missing: 2 } } });
    render(<SkillHistoryPanel />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/2 lines the audit log knows are changed or missing/);
    fireEvent.change(screen.getByLabelText('Skill name'), { target: { value: 'my notes' } });
    fireEvent.click(screen.getByRole('button', { name: 'show changes' }));
    await waitFor(() => expect(fn.mock.calls.some(([u]) => String(u).includes('name=my%20notes'))).toBe(true));
  });
});
