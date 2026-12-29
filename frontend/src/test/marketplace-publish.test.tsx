// @ts-nocheck
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MarketplacePanel } from '../gap';

const REV = 'a'.repeat(64);
const revision = (over = {}) => ({ revision: REV, sha256: 'b'.repeat(64), version: '2.0', published_at: '2026-12-01', review_status: 'approved', signed: true, agents: [], requires: [], description: 'Current package', author: 'Owner', ...over });
const TARGET = { id: 'example-org--skills', repo: 'example-org/skills', base: 'main', path: 'skills', key_name: 'github_token', status: 'active' };
const row = (over) => ({ id: '0123456789ab', action: 'publish', name: 'weather', version: '1.0', repo: 'example-org/skills', folder: 'skills/weather', state: 'merged', url: 'https://github.com/example-org/skills/pull/7', ...over });
const json = (body, status = 200) => Promise.resolve({ ok: status < 400, status, json: async () => body });

let publishing; let answers; let calls;
beforeEach(() => {
  localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm');
  publishing = { targets: [TARGET], publications: [] }; answers = {}; calls = [];
});

async function open(current = revision()) {
  global.fetch = vi.fn((url, init) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    if (init?.method && init.method !== 'GET') {
      calls.push([init.method, path, init.body ? JSON.parse(init.body) : null, init.headers['X-Admin-Token']]);
      return answers[path] ? answers[path]() : json({ ok: true, task_id: 41, status: 'pending_approval' }, 202);
    }
    if (path === '/api/skills/publishing') return json(publishing);
    if (path.includes('/install-preview')) return json({ source_revision: 'e'.repeat(64), installed: false, added: [], changed: [], removed: [], unchanged: 0 });
    if (path.endsWith('/versions')) return json({ name: 'weather', current, archived: [] });
    return json({ skills: [{ name: 'weather', version: '2.0', review_status: current.review_status }] });
  });
  render(<MarketplacePanel />);
  fireEvent.click(await screen.findByRole('button', { name: /review revisions for weather/i }));
  return screen.findByRole('region', { name: /publish to github/i });
}

describe('publishing a catalog skill to GitHub', () => {
  it('asks to publish the revision on screen and says that nothing is sent yet', async () => {
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'Ask to publish to example-org/skills' }));
    expect(await screen.findByText(/Request 41 waits on the Decisions page\. Nothing is sent before you approve it/)).toBeTruthy();
    expect(calls).toEqual([['POST', '/api/skills/publishing/publish', { name: 'weather', target: TARGET.id, expected_revision: REV }, 'adm']]);
  });

  it('offers no publishing for a revision that is not approved, nor to a target that waits', async () => {
    publishing.targets.push({ ...TARGET, id: 'example-org--other', repo: 'example-org/other', status: 'pending' });
    await open(revision({ review_status: 'pending' }));
    expect((await screen.findByRole('button', { name: 'Ask to publish to example-org/skills' })).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: 'Ask to publish to example-org/other' })).toBeNull();
    expect(screen.getByText('Approve this catalog revision before publishing it.')).toBeTruthy();
  });

  it('shows what the repository decided and asks to restore the earlier folder', async () => {
    publishing.publications = [
      row({ id: 'aaaaaaaaaaaa', state: 'closed', decision: 'rejected' }), row({ id: 'dddddddddddd', state: 'closed', decision: 'withdrawn' }), row({}), row({ id: 'bbbbbbbbbbbb', name: 'someone-else' }),
      row({ id: 'cccccccccccc', state: 'failed', url: '', reason_text: 'GitHub refused the stored key; store a new one' })];
    await open();
    expect(await screen.findByText('accepted: merged')).toBeTruthy();
    expect(screen.getByText('rejected: closed without merging')).toBeTruthy();
    expect(screen.getByText('closed by you')).toBeTruthy();
    expect(screen.getByText('GitHub refused the stored key; store a new one')).toBeTruthy();
    expect(screen.getAllByRole('link', { name: 'pull request' })).toHaveLength(3);
    fireEvent.click(screen.getByRole('button', { name: 'Ask to take back 0123456789ab' }));
    await waitFor(() => expect(calls.map((c) => c[1])).toEqual(['/api/skills/publishing/0123456789ab/rollback']));
  });

  it('checks an open pull request and says why the hub refused', async () => {
    publishing.publications = [row({ state: 'open' })];
    answers['/api/skills/publishing/0123456789ab/refresh'] = () => json({ ok: true, publication: { state: 'merged' } });
    answers['/api/skills/publishing/0123456789ab/rollback'] = () => json({ error: 'already_requested', detail: 'closing this pull request already waits for your decision' }, 409);
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'Check 0123456789ab' }));
    expect(await screen.findByText('example-org/skills: accepted: merged')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Ask to take back 0123456789ab' }));
    expect((await screen.findByRole('alert')).textContent).toContain('closing this pull request already waits for your decision');
  });

  it('asks to add a repository with its branch, folder and stored key', async () => {
    publishing.targets = [];
    await open();
    fireEvent.change(screen.getByLabelText('owner/repository'), { target: { value: 'example-org/skills' } });
    fireEvent.click(screen.getByRole('button', { name: 'ask to add', hidden: true }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].slice(0, 3)).toEqual(['POST', '/api/skills/publishing/targets', { repo: 'example-org/skills', base: 'main', path: 'skills', key_name: 'github_token' }]);
  });
});
