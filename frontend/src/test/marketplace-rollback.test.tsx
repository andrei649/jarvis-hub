// @ts-nocheck
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MarketplacePanel } from '../gap';

const current = { revision: 'a'.repeat(64), sha256: 'b'.repeat(64), version: '2.0', published_at: '2026-12-01', review_status: 'approved', signed: true, agents: ['frigga'], requires: ['calendar'], description: 'Current package', author: 'Owner' };
const previous = { ...current, revision: 'c'.repeat(64), sha256: 'd'.repeat(64), version: '1.0', review_status: 'pending', signed: false, requires: ['weather'], description: 'Earlier package' };
const versions = { name: 'weather', current, archived: [previous] };
const preview = { source_revision: 'e'.repeat(64), installed: true, added: ['new.py'], changed: ['main.py'], removed: ['old.py'], unchanged: 1, signature_check: 'integrity_only' };

beforeEach(() => { localStorage.clear(); localStorage.setItem('hud.admin_token', 'adm'); });

function mockApi(post = () => Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true }) }), entries = [{ name: 'weather', version: '2.0', review_status: 'approved' }], previewResult = preview) {
  const fn = vi.fn((url, init) => {
    if (init?.method === 'POST') return post(url, init);
    const body = String(url).includes('/install-preview?') ? previewResult : String(url).endsWith('/versions') ? versions : { skills: entries };
    return Promise.resolve({ ok: true, status: 200, json: async () => body });
  });
  global.fetch = fn;
  return fn;
}

async function openVersions() {
  fireEvent.click(await screen.findByRole('button', { name: /review revisions for weather/i }));
  await screen.findByText(/Earlier package/);
}

function posts(fn, path) { return fn.mock.calls.filter(([url, init]) => String(url).endsWith(path) && init?.method === 'POST'); }

describe('MarketplacePanel revisions', () => {
  it('shows all catalog entries, revision proof and the installed preview', async () => {
    const fn = mockApi(undefined, Array.from({ length: 12 }, (_, i) => ({ name: i === 11 ? 'weather' : `skill-${i}`, version: '2.0' })));
    render(<MarketplacePanel />);
    await openVersions();
    expect(screen.getAllByText(/Current package/).length).toBeGreaterThan(0);
    const details = screen.getByText(previous.sha256).closest('details');
    expect(details.open).toBe(false);
    fireEvent.click(details.querySelector('summary'));
    expect(details.open).toBe(true);
    expect(screen.getByText(/signature present/i)).toBeTruthy();
    expect(screen.getByText(/signature absent/i)).toBeTruthy();
    await screen.findByText('main.py');
    expect(screen.getByText('new.py')).toBeTruthy();
    expect(screen.getByText('old.py')).toBeTruthy();
    expect(screen.getByText(/checksum verified. Signer not verified/i)).toBeTruthy();
    expect(screen.getByRole('radio', { name: /1\.0, published 2026-12-01, SHA-256 d+/i })).toBeTruthy();
    expect(fn.mock.calls.find(([url]) => String(url).endsWith('/weather/versions'))[1].headers['X-Admin-Token']).toBe('adm');
    expect(fn.mock.calls.find(([url]) => String(url).includes('/install-preview?'))[1].headers['X-Admin-Token']).toBe('adm');
  });

  it('requires an archived selection and confirmation before catalog restore', async () => {
    const fn = mockApi();
    render(<MarketplacePanel />);
    await openVersions();
    expect(posts(fn, '/weather/rollback')).toHaveLength(0);
    fireEvent.click(screen.getByRole('radio', { name: /1\.0/ }));
    fireEvent.click(screen.getByRole('button', { name: /restore catalog revision/i }));
    expect(posts(fn, '/weather/rollback')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: /confirm restore catalog revision/i }));
    await waitFor(() => expect(posts(fn, '/weather/rollback')).toHaveLength(1));
    expect(JSON.parse(posts(fn, '/weather/rollback')[0][1].body)).toEqual({ expected_revision: current.revision, target_revision: previous.revision });
    const feedback = await screen.findByText(/Catalog revision restored\. Installed files were not changed/i);
    expect(feedback.getAttribute('role')).toBe('status');
  });

  it('reviews the current revision and requires install preview plus typed confirmation', async () => {
    const fn = mockApi();
    render(<MarketplacePanel />);
    await openVersions();
    fireEvent.click(screen.getByRole('button', { name: /reject current revision/i }));
    fireEvent.click(screen.getByRole('button', { name: /confirm reject current revision/i }));
    await waitFor(() => expect(posts(fn, '/review')).toHaveLength(1));
    expect(JSON.parse(posts(fn, '/review')[0][1].body)).toEqual({ name: 'weather', status: 'rejected', expected_revision: current.revision });
    await screen.findByText('main.py');
    fireEvent.click(screen.getByRole('button', { name: /install current catalog revision/i }));
    expect(screen.getAllByText(/back up local edits/i).length).toBeGreaterThan(0);
    expect(posts(fn, '/install')).toHaveLength(0);
    fireEvent.change(screen.getByRole('textbox', { name: /type install/i }), { target: { value: 'INSTALL' } });
    fireEvent.click(screen.getByRole('button', { name: /confirm install current catalog revision/i }));
    await waitFor(() => expect(posts(fn, '/install')).toHaveLength(1));
    expect(JSON.parse(posts(fn, '/install')[0][1].body)).toEqual({ name: 'weather', expected_revision: current.revision, expected_source: preview.source_revision });
  });

  it('clears selection on 409 and requires another revision read', async () => {
    const fn = mockApi(() => Promise.resolve({ ok: false, status: 409, json: async () => ({ error: 'stale revision' }) }));
    render(<MarketplacePanel />);
    await openVersions();
    fireEvent.click(screen.getByRole('radio', { name: /1\.0/ }));
    fireEvent.click(screen.getByRole('button', { name: /restore catalog revision/i }));
    fireEvent.click(screen.getByRole('button', { name: /confirm restore catalog revision/i }));
    await screen.findByText(/stale revision or local files changed/i);
    expect(screen.queryByRole('radio', { name: /1\.0/ })).toBeNull();
    expect(posts(fn, '/weather/rollback')).toHaveLength(1);
  });

  it('keeps catalog restore available when install preview fails but disables install', async () => {
    const fn = vi.fn((url, init) => Promise.resolve(String(url).includes('/install-preview?')
      ? { ok: false, status: 409, json: async () => ({ error: 'stale preview' }) }
      : { ok: true, status: 200, json: async () => String(url).endsWith('/versions') ? versions : { skills: [{ name: 'weather' }] } }));
    global.fetch = fn;
    render(<MarketplacePanel />);
    await openVersions();
    await screen.findByText(/catalog changed.*review revisions again/i);
    expect(screen.getByRole('button', { name: /install current catalog revision/i }).disabled).toBe(true);
    fireEvent.click(screen.getByRole('radio', { name: /1\.0/ }));
    expect(screen.getByRole('button', { name: /restore catalog revision/i }).disabled).toBe(false);
  });

  it('ignores a late revision response after another package is selected', async () => {
    let finishWeather;
    const fn = vi.fn((url) => {
      if (String(url).endsWith('/weather/versions')) return new Promise((resolve) => { finishWeather = resolve; });
      const body = String(url).endsWith('/cloud/versions')
        ? { name: 'cloud', current: { ...current, description: 'Cloud package' }, archived: [] }
        : String(url).includes('/install-preview?') ? preview
          : { skills: [{ name: 'weather' }, { name: 'cloud' }] };
      return Promise.resolve({ ok: true, status: 200, json: async () => body });
    });
    global.fetch = fn;
    render(<MarketplacePanel />);
    fireEvent.click(await screen.findByRole('button', { name: /review revisions for weather/i }));
    fireEvent.click(screen.getByRole('button', { name: /review revisions for cloud/i }));
    await screen.findByText(/Cloud package/);
    finishWeather({ ok: true, status: 200, json: async () => versions });
    await waitFor(() => expect(screen.queryByText(/Earlier package/)).toBeNull());
    expect(screen.getByRole('region', { name: /revisions for cloud/i })).toBeTruthy();
  });

  it('explains an empty archive and a broker-only package without enabling install', async () => {
    global.fetch = vi.fn((url) => Promise.resolve(String(url).includes('/install-preview?')
      ? { ok: false, status: 403, json: async () => ({ error: 'acquired packages deploy via the sandbox broker' }) }
      : { ok: true, status: 200, json: async () => String(url).endsWith('/versions') ? { ...versions, archived: [] } : { skills: [{ name: 'weather' }] } }));
    render(<MarketplacePanel />);
    fireEvent.click(await screen.findByRole('button', { name: /review revisions for weather/i }));
    await screen.findByText(/no archived revision available/i);
    await screen.findByText(/sandbox broker/i);
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.getByRole('button', { name: /install current catalog revision/i }).disabled).toBe(true);
  });

  it('shows broker-managed rows and review status in the listing', async () => {
    mockApi(undefined, [
      { name: 'weather', version: '2.0', review_status: 'approved', installable: true },
      { name: 'broker-skill', version: '1.0', installable: false },
    ]);
    render(<MarketplacePanel />);
    await screen.findByText('broker-skill');
    expect(screen.getByText('approved')).toBeTruthy();
    expect(screen.getByText(/deploy through the sandbox broker/i)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /review revisions for broker-skill/i })).toBeNull();
  });
});
