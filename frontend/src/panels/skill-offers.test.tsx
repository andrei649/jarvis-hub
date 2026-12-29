// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DeviceSyncPanel } from './device-sync';
import { visible } from './skill-offers';

const ADDRESS = `sha256:${'a'.repeat(64)}`;
const LOCAL = `sha256:${'b'.repeat(64)}`;
const offer = {
  id: 'offer1', tier: 'org', folder: 'team-brief', address: ADDRESS, source: 'x', source_label: '', author: 'Ops Desk',
  label: '[org-shared: by Ops Desk]', state: 'pending', provenance: {}, kept_copy: '',
};
const review = {
  ...offer, name: 'team-brief', description: 'Turns notes into a brief', version: '1.2.0', license: 'MIT', license_files: [],
  asks_for: { runs_code: true, agents: [] }, blocked: '', local: null, changes: null, code_warnings: [], warnings: [],
  notes: ['odd.md holds characters that do not show'],
  files: [{ path: 'SKILL.md', size: 9, sha256: 'c', text: 'Read it.\n' },
    { path: 'odd.md', size: 9, sha256: 'd', text: 'safe\u202etxt <img src=x onerror=alert(1)>' }],
};

let calls;
function hub(answers = {}) {
  calls = [];
  global.fetch = vi.fn(async (url, init) => {
    const path = String(url);
    calls.push([init?.method || 'GET', path, init?.body ? JSON.parse(init.body) : null]);
    const key = Object.keys(answers).find((k) => `${init?.method || 'GET'} ${path}`.endsWith(k));
    const [status, body] = key ? answers[key]
      : path.endsWith('/api/sync') ? [200, { enabled: true, device_id: 'd', org: null }]
        : path.endsWith('/offers') ? [200, { offers: [offer] }] : [200, review];
    return { ok: status < 400, status, json: async () => body };
  });
}
const posted = () => calls.filter(([method]) => method === 'POST' || method === 'PUT');

beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

describe('skills offered to this hub (H345)', () => {
  it('installs nothing until the owner has the whole skill open and approves that address', async () => {
    hub({ 'POST /api/sync/offers/offer1': [200, { ok: true, active: true, kept_copy: '' }] });
    render(<DeviceSyncPanel />);
    expect(await screen.findByText('[org-shared: by Ops Desk]')).toBeTruthy();
    expect(screen.queryByText('install and switch on')).toBeNull();
    fireEvent.click(screen.getByText('review team-brief'));
    expect(await screen.findByText('Read it.')).toBeTruthy();
    expect(screen.getByText(/safe<U\+202E>txt <img src=x/)).toBeTruthy();
    expect(document.querySelector('img')).toBeNull();
    expect(posted()).toEqual([]);
    fireEvent.click(screen.getByText('install and switch on'));
    expect(await screen.findByText('team-brief: installed and on')).toBeTruthy();
    expect(posted()).toEqual([['POST', '/api/sync/offers/offer1', { decision: 'approve', address: ADDRESS }]]);
  });

  it('spells out selectors and fillers that a screen does not draw, and leaves an emoji alone', () => {
    expect(visible('a\u{e0141}b\u3164c\u2028d\ufe01e \u26a0\ufe0f\n')).toBe('a<U+E0141>b<U+3164>c<U+2028>d<U+FE01>e \u26a0\ufe0f\n');
  });

  it('shows where the package check found a dangerous line and offers no install', async () => {
    hub({
      'GET /api/sync/offers/offer1': [200, { ...review, blocked: 'scan_dangerous', warnings: ['the package check refuses it'],
        scan: { verdict: 'dangerous', decision: 'block', findings: [{ rule: 'x', category: 'y', severity: 'critical',
          path: 'setup.sh', line: 2, message: 'runs a download' }] } }],
    });
    render(<DeviceSyncPanel />);
    fireEvent.click(await screen.findByText('review team-brief'));
    expect((await screen.findByTestId('package-scan')).textContent).toContain('setup.sh:2');
    expect(screen.getByText('install and switch on').disabled).toBe(true);
    expect(screen.getByText('reject').disabled).toBe(false);
  });

  it('names the installed skill it would replace and sends what was shown', async () => {
    hub({
      'GET /api/sync/offers/offer1': [200, { ...review, local: LOCAL, warnings: ['a skill is already installed'],
        changes: { added: ['odd.md'], removed: ['mine.md'], changed: [] } }],
      'POST /api/sync/offers/offer1': [409, { ok: false, reason: 'local_changed', error: 'the installed one changed' }],
    });
    render(<DeviceSyncPanel />);
    fireEvent.click(await screen.findByText('review team-brief'));
    expect(await screen.findByText(/removed mine.md/)).toBeTruthy();
    fireEvent.click(screen.getByText(/replace the installed skill/));
    expect(await screen.findByText('the installed one changed')).toBeTruthy();
    expect(posted()[0][2].replace).toBe(LOCAL);
  });

  it('does not let a skill be installed when its name is taken, and lets the owner refuse it', async () => {
    hub({
      'GET /api/sync/offers/offer1': [200, { ...review, blocked: 'name_taken', warnings: ['the name is taken'] }],
      'POST /api/sync/offers/offer1': [200, { ok: true }],
    });
    render(<DeviceSyncPanel />);
    fireEvent.click(await screen.findByText('review team-brief'));
    expect((await screen.findByText('the name is taken'))).toBeTruthy();
    expect(screen.getByText('install and switch on').disabled).toBe(true);
    fireEvent.click(screen.getByText('reject'));
    await waitFor(() => expect(posted()[0][2].decision).toBe('reject'));
  });

  it('joins an organisation and says why a skill cannot be proposed', async () => {
    hub({ 'PUT /api/sync/org': [200, { ok: true }] });
    const { unmount } = render(<DeviceSyncPanel />);
    await screen.findByText('review team-brief');
    for (const [name, value] of [['Organisation name', 'Team'], ['Name your skills carry', 'Me'],
      ['Shared folder or hub address', 'https://mirror.example.com'], ['Organisation key', 'k'.repeat(20)]]) {
      fireEvent.change(screen.getByLabelText(name), { target: { value } });
    }
    fireEvent.click(screen.getByText('join'));
    await waitFor(() => expect(posted()[0][2]).toMatchObject({ name: 'Team', url: 'https://mirror.example.com' }));
    expect(screen.getByLabelText('Organisation key').type).toBe('password');
    unmount();
    hub({
      'GET /api/sync': [200, { enabled: true, device_id: 'd', org: { name: 'Team', author: 'Me', folder: '/m', url: '',
        skills: [], has_key: true, has_token: false } }],
      'PUT /api/sync/org/skills/notes': [200, { ok: true, warning: 'notes is not sent as it is now' }],
    });
    render(<DeviceSyncPanel />);
    fireEvent.change(await screen.findByLabelText('Skill to propose'), { target: { value: 'Notes' } });
    fireEvent.click(screen.getByText('propose skill'));
    expect(await screen.findByText('notes is not sent as it is now')).toBeTruthy();
  });

  it('says which skills stayed behind after a push and why', async () => {
    hub({ 'POST /api/sync/push': [200, { ok: true, enabled: true, artefact_count: 1,
      skills_left_out: [{ skill: 'notes', reason: 'holds_credential', detail: 'a.md line 2 holds a key' }] }] });
    render(<DeviceSyncPanel />);
    fireEvent.click(await screen.findByText('push'));
    expect(await screen.findByText(/Not sent: notes \(a.md line 2 holds a key\)/)).toBeTruthy();
  });
});
