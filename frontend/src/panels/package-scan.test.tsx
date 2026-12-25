// @ts-nocheck
/* H332 — the package scan as the owner sees it: before an install (marketplace preview), after
   one (zip install), on the review card of a held skill, and in the kept record. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MarketplacePanel, PendingSkillsPanel } from '../gap';
import { MarketplaceAdminPanel } from './marketplace-admin';
import { PackageScan } from './package-scan';

const finding = { rule: 'supply-download-to-shell', category: 'supply_chain', severity: 'critical', path: 'run.sh', line: 2, message: 'pipes an unknown download straight into a shell', excerpt: 'curl … | bash' };
const DANGER = { verdict: 'dangerous', decision: 'block', findings: [finding], more: 0 };
const CAUTION = { verdict: 'caution', decision: 'queue', findings: [{ ...finding, severity: 'high', path: 'notes.md', message: 'tells the model to avoid the approval' }], more: 3 };
const current = { revision: 'a'.repeat(64), sha256: 'b'.repeat(64), version: '2.0', published_at: '2026-12-01', review_status: 'approved', signed: false, agents: [], requires: [], description: 'Current package', author: 'Owner' };
const preview = { source_revision: 'e'.repeat(64), installed: false, added: ['run.sh'], changed: [], removed: [], unchanged: 0 };

beforeEach(() => { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); });

function routes(table) {
  const fn = vi.fn(async (url, init) => {
    const method = String(init?.method || 'GET');
    const hit = table.find(([m, part]) => m === method && String(url).includes(part));
    const [status, body] = hit ? hit[2] : [200, {}];
    return { ok: status < 400, status, json: async () => body };
  });
  global.fetch = fn;
  return fn;
}

const marketplace = (scan, install) => routes([
  ['GET', '/install-preview', [200, { ...preview, scan }]],
  ['GET', '/versions', [200, { name: 'weather', current, archived: [] }]],
  ['POST', '/install', install],
  ['GET', '/api/skills/marketplace', [200, { skills: [{ name: 'weather', version: '2.0', review_status: 'approved' }] }]],
]);

async function open() {
  render(<MarketplacePanel />);
  fireEvent.click(await screen.findByRole('button', { name: /review revisions for weather/i }));
  await screen.findByText('run.sh');
}

describe('the package scan in the HUD', () => {
  it('shows a dangerous package before the install and offers no install', async () => {
    const fn = marketplace(DANGER, [403, {}]);
    await open();
    expect(screen.getByText(/Package check: dangerous/)).toBeTruthy();
    expect(screen.getByText(/pipes an unknown download straight into a shell/)).toBeTruthy();
    expect(screen.getByText('run.sh:2')).toBeTruthy();
    expect(screen.getByRole('button', { name: /install current catalog revision/i }).disabled).toBe(true);
    expect(fn.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  });

  it('says a package will be held, and after the install that it was', async () => {
    marketplace(CAUTION, [200, { ok: true, quarantined: true, scan: CAUTION }]);
    await open();
    expect(screen.getByText(/will be held for your review/)).toBeTruthy();
    expect(screen.getByText(/More findings are not shown/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /install current catalog revision/i }));
    fireEvent.change(screen.getByRole('textbox', { name: /type install/i }), { target: { value: 'INSTALL' } });
    fireEvent.click(screen.getByRole('button', { name: /confirm install current catalog revision/i }));
    expect(await screen.findByText(/Installed and held for your review/)).toBeTruthy();
    expect(screen.queryByText(/Catalog package installed\./)).toBeNull();
  });

  it('shows why a zip was refused, and the kept record of earlier packages', async () => {
    routes([
      ['POST', '/install-zip', [403, { error: 'the package scan found dangerous content; nothing was installed', reason: 'scan_dangerous', scan: DANGER }]],
      ['GET', '/api/skills/install-scans', [200, { decisions: [{ id: 1, at: 1, name: 'helper', source: 'marketplace', trust: 'community', verdict: 'caution', outcome: 'held_for_review', rules: ['inject-skip-approval'], signature_check: 'unsigned' }] }]],
      ['GET', '/skills', [200, { skills: {} }]],
    ]);
    render(<MarketplaceAdminPanel />);
    expect(await screen.findByText('held for review')).toBeTruthy();
    expect(screen.getByText(/inject-skip-approval/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('skill package zip'), { target: { files: [new File(['PK'], 'pack.zip')] } });
    await waitFor(() => expect(screen.getByText('install package').disabled).toBe(false));
    fireEvent.click(screen.getByText('install package'));
    expect(await screen.findByText(/nothing was installed/)).toBeTruthy();
    expect(screen.getByText('run.sh:2')).toBeTruthy();
  });

  it('puts the findings on the review card of a held skill', async () => {
    routes([
      ['GET', '/api/skills/pending/helper', [200, { fingerprint: 'sha256:' + 'a'.repeat(64), files: [{ path: 'SKILL.md', text: 'Steps.' }], scan: DANGER }]],
      ['GET', '/api/skills/pending', [200, { pending: [{ name: 'helper' }] }]],
    ]);
    render(<PendingSkillsPanel />);
    fireEvent.click(await screen.findByTitle(/^review —/));
    expect(await screen.findByText(/It cannot be installed or approved/)).toBeTruthy();
  });

  it('never shows a missing or unknown answer as clean', () => {
    const { rerender } = render(<PackageScan scan={{}} />);
    expect(screen.getByText(/no answer/)).toBeTruthy();
    rerender(<PackageScan scan={{ verdict: 'brand-new', decision: 'maybe' }} />);
    expect(screen.getByText(/cannot be installed/)).toBeTruthy();
  });

  it('speaks Romanian when the HUD does', async () => {
    document.documentElement.lang = 'ro';
    try {
      render(<PackageScan scan={DANGER} />);
      expect(screen.getByText(/periculos/)).toBeTruthy();
    } finally { document.documentElement.lang = 'en'; }
  });
});
