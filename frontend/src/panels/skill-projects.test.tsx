// @ts-nocheck
/* H343 — a project's own skills in the Pending Skills panel: the owner sees which projects carry
   some, trusts one, reviews a held skill and approves exactly the files shown. fetch is mocked. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { PendingSkillsPanel } from '../gap';
import { ProjectSkills } from './skill-projects';

const ROOT = '/work/shop';
const MARK = 'sha256:' + 'a'.repeat(64);
const held = { path: '.agents/skills/deploy', name: 'deploy', state: 'doubtful', reason: 'needs your review', verdict: 'caution', approved: false };

beforeEach(() => { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); });

function hub({ trust = 'trusted', detail = {}, approve = [200, {}] } = {}) {
  const fn = vi.fn(async (url, init) => {
    const u = String(url), post = init?.method === 'POST';
    const [status, body] = post ? (u.endsWith('/approve') ? approve : [200, {}])
      : u.includes('/skill?') ? [200, { files: [{ path: 'SKILL.md', text: 'Deploy the shop.' }], scan: { verdict: 'caution', decision: 'queue', findings: [] }, fingerprint: MARK, approved: false, ...detail }]
        : u.includes('/project?') ? [200, { root: ROOT, trust, skills: [held] }]
          : u.endsWith('/api/skill-projects') ? [200, { projects: [{ root: ROOT, trust, skills: 1, exists: true }] }]
            : [200, { pending: [], proposals: [], batches: [] }];
    return { ok: status < 400, status, json: async () => body };
  });
  global.fetch = fn;
  return fn;
}
const posts = (fn) => fn.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url, init]) => [String(url), JSON.parse(init.body)]);

describe('ProjectSkills', () => {
  it('stands in the Pending Skills panel and trusts a project after a confirmation', async () => {
    const fn = hub({ trust: 'untrusted' });
    render(<PendingSkillsPanel />);
    const section = await screen.findByRole('region', { name: 'Project skills' });
    expect(section.textContent).toContain('not trusted');
    fireEvent.click(await screen.findByRole('button', { name: `trust ${ROOT}` }));
    expect(posts(fn)).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'trust' }));
    await waitFor(() => expect(posts(fn)).toEqual([[expect.stringContaining('/api/skill-projects/trust'), { root: ROOT }]]));
  });

  it('shows why a skill is not used, and approves the files it showed', async () => {
    const fn = hub();
    render(<ProjectSkills />);
    fireEvent.click(await screen.findByRole('button', { name: `skills of ${ROOT}` }));
    await screen.findByText(/needs your review/);
    fireEvent.click(screen.getByRole('button', { name: `review ${held.path}` }));
    await screen.findByText('Deploy the shop.');
    fireEvent.click(screen.getByRole('button', { name: `approve ${held.path}` }));
    fireEvent.click(screen.getByRole('button', { name: 'approve' }));
    await waitFor(() => expect(posts(fn)).toEqual([[expect.stringContaining('/approve'),
      { root: ROOT, path: held.path, expected_fingerprint: MARK }]]));
  });

  it('offers no approval of a dangerous skill', async () => {
    hub({ detail: { scan: { verdict: 'dangerous', decision: 'block', findings: [] } } });
    render(<ProjectSkills />);
    fireEvent.click(await screen.findByRole('button', { name: `skills of ${ROOT}` }));
    fireEvent.click(await screen.findByRole('button', { name: `review ${held.path}` }));
    expect((await screen.findByRole('button', { name: `approve ${held.path}` })).disabled).toBe(true);
  });

  it('ends the trust, and is silent when no project has skills', async () => {
    const fn = hub();
    const { unmount } = render(<ProjectSkills />);
    fireEvent.click(await screen.findByRole('button', { name: `stop trusting ${ROOT}` }));
    await waitFor(() => expect(posts(fn)[0]).toEqual([expect.stringContaining('/untrust'), { root: ROOT }]));
    unmount();
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ projects: [] }) }));
    const { container } = render(<ProjectSkills />);
    await waitFor(() => expect(container.textContent).toBe(''));
  });

  it('says why an installed skill is held in the pending list', async () => {
    global.fetch = vi.fn(async (url) => ({ ok: true, status: 200, json: async () =>
      String(url).endsWith('/pending') ? { pending: [{ name: 'notes', held: 'changed', reason: 'its files changed after you approved them' }] } : {} }));
    render(<PendingSkillsPanel />);
    expect((await screen.findByText(/its files changed after you approved them/))).toBeTruthy();
  });
});
