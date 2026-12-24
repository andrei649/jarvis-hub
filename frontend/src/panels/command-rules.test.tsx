// @ts-nocheck
/* H482 — the panel shows what runs without asking, what only waits and what is only suggested;
   asking files a card for exactly the row, and a refusal is said in the hub's words. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { PermissionsPanel } from './permissions';

const RULES = '/api/permissions/command-rules';
const place = { target: 'local-host', agent: 'jarvis', folder: '/srv/work' };
const STATE = {
  ok: true,
  rules: [{ id: 'r1', pattern: 'cargo test *', paused: null, ...place }, { id: 'r2', pattern: 'npm run lint', paused: 'the approval mode is not auto', ...place }],
  waiting: [{ task_id: 41, status: 'blocked', pattern: 'pytest *', ...place }],
  suggestions: { audited: true, items: [{ key: 'k1', pattern: 'git status', times: 5, examples: ['git status'], ...place }] },
};
const LEDGER = { enabled: true, active: 1, grants: [], default_deny: [], audit: [] };

function hub(rules, post = { ok: true, task_id: 42 }) {
  const fn = vi.fn().mockImplementation((url, init) => {
    const path = String(url);
    const posted = init?.method === 'POST';
    const value = path.includes(RULES) ? (posted ? post : rules) : posted ? { ok: true } : LEDGER;
    return Promise.resolve(value.__status
      ? { ok: false, status: value.__status, json: async () => value.body }
      : { ok: true, status: 200, json: async () => value });
  });
  global.fetch = fn;
  return fn;
}

const section = () => screen.getByRole('region', { name: 'Terminal commands without asking' });
const posts = (fn) => fn.mock.calls.filter((c) => c[1]?.method === 'POST');

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('command rules in the Permissions panel', () => {
  it('tells apart what is in force, what waits and what is only suggested', async () => {
    const fn = hub(STATE);
    render(<PermissionsPanel />);
    await waitFor(() => expect(section().textContent).toContain('cargo test *'));
    const text = section().textContent;
    expect(text).toContain('in forcecargo test * · jarvis on local-host · /srv/work');
    expect(text).toContain('asks, because the approval mode is not auto');
    expect(text).toContain('not in forcepytest *');
    expect(text).toContain('card #41 waits in the decision inbox');
    expect(text).toContain('5× approvedgit status');
    expect(within(section()).queryByRole('button', { name: /pytest/ })).toBeNull();
    expect(posts(fn)).toEqual([]);
  });

  it('files the card for exactly the suggested rule and says it is not in force yet', async () => {
    const fn = hub(STATE);
    render(<PermissionsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Ask for the rule git status' }));
    await waitFor(() => expect(within(section()).getByRole('alert').textContent)
      .toBe('Card #42 waits in the decision inbox. git status asks until you approve it.'));
    expect(posts(fn)).toHaveLength(1);
    expect(JSON.parse(posts(fn)[0][1].body)).toEqual({ pattern: 'git status', ...place });
  });

  it('says a refusal in the words of the hub', async () => {
    hub(STATE, { __status: 409, body: { ok: false, reason: 'already_waiting', message: 'A request for exactly this is already waiting for your answer.' } });
    render(<PermissionsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Ask for the rule git status' }));
    await waitFor(() => expect(within(section()).getByRole('alert').textContent)
      .toBe('No card was filed: A request for exactly this is already waiting for your answer.'));
  });

  it('ends a rule by its id', async () => {
    const fn = hub(STATE);
    render(<PermissionsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'End the rule cargo test *' }));
    await waitFor(() => expect(within(section()).getByRole('alert').textContent).toBe('Ended. cargo test * asks again.'));
    expect(String(posts(fn)[0][0])).toContain('/api/permissions/r1/revoke');
  });

  it('says that nothing is suggested when the audit log does not verify', async () => {
    hub({ ...STATE, rules: [], waiting: [], suggestions: { audited: false, items: [] } });
    render(<PermissionsPanel />);
    await waitFor(() => expect(section().textContent).toContain('the audit log is missing or does not verify'));
    expect(section().textContent).toContain('None. Every terminal command asks.');
  });

  it('shows a rule in the ledger by its command, not by its key', async () => {
    const fn = hub(STATE);
    const was = fn.getMockImplementation();
    const row = { id: 'r1', surface: 'command_rule', key: 'a'.repeat(64), scope: 'always', status: 'active', terms: { pattern: 'cargo doc', ...place } };
    fn.mockImplementation((url, init) => (String(url).endsWith('/api/permissions')
      ? Promise.resolve({ ok: true, status: 200, json: async () => ({ ...LEDGER, enabled: false, grants: [row] }) }) : was(url, init)));
    render(<PermissionsPanel />);
    await waitFor(() => expect(screen.getByText('cargo doc · jarvis on local-host · /srv/work')).toBeTruthy());
    expect(document.body.textContent).toContain('except the permissions below that carry their own terms');
  });
});
