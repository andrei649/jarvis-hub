// @ts-nocheck
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { AcquisitionPanel } from '../gap';

const PID = 'c'.repeat(32);
const HASH = 'd'.repeat(64);
const row = {
  proposal_id: PID, name: 'acme_parser', version: '0.1.0', status: 'pending', package_hash: HASH,
  created_at: 1750000000, decided_at: null, replaces: null, can_decide: true,
  request: { request_id: 'e'.repeat(32), agent_id: 'jarvis', reason: 'tool_not_allowed', occurrences: 1 },
  card: { task_id: 9, status: 'blocked', reason: null },
};
const detail = { ...row, entrypoint: 'run', source: 'def run(p):\n    return p  # \u202ehidden', tests: 'import unittest',
  scan: { verdict: 'safe', counts: {}, rules: [] }, signing_key: true };
const status = { enabled: true, status: 'ready', reason: null, states: {}, reuse: {}, packages: [],
  audit: { status: 'healthy', chain_valid: true } };

let hub;
const reply = (body, code = 200) => Promise.resolve({ ok: code < 400, status: code, json: async () => body });
const calls = (part) => vi.mocked(global.fetch).mock.calls.filter(([url]) => String(url).includes(part));

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('hud.admin_token', 'owner-token');
  hub = { proposals: [row], signing_key: true, decision: () => reply({ status: 'installed', name: 'acme_parser', task_id: 9 }) };
  global.fetch = vi.fn((url) => {
    const path = String(url);
    if (path.endsWith('/decision')) return hub.decision();
    if (path.endsWith('/rollback')) return reply({ status: 'refused', reason: 'signing_store_unavailable', needs: [hub.lost] }, 409);
    if (path.endsWith('/signing-key')) { hub.signing_key = true; return reply({ status: 'created' }); }
    if (path.endsWith(`/proposals/${PID}`)) return reply(detail);
    if (path.includes('/proposals')) return reply({ enabled: true, status: 'ready', signing_key: hub.signing_key, signing_key_lost: hub.lost, proposals: hub.proposals });
    if (path.includes('/requests')) return reply({ enabled: true, requests: [] });
    if (path.includes('/events')) return reply({ enabled: true, events: [] });
    return reply({ ...status, packages: hub.packages || [] });
  });
});

const readIt = async () => {
  fireEvent.click(await screen.findByRole('button', { name: 'Read acme_parser' }));
  return screen.findByRole('region', { name: 'source of acme_parser' });
};

describe('generated capabilities on the Acquisition page (H353)', () => {
  it('offers an approval only under the source that was read, and quotes that package', async () => {
    render(<AcquisitionPanel />);
    await screen.findByText('waiting for you');
    expect(screen.queryByRole('button', { name: 'Approve acme_parser' })).toBeNull();

    const shown = await readIt();
    expect(within(shown).getByLabelText('main.py of acme_parser').textContent).toBe('def run(p):\n    return p  # \\u{202e}hidden');
    expect(within(shown).getByLabelText('tests of acme_parser').textContent).toBe('import unittest');

    fireEvent.click(screen.getByRole('button', { name: 'Approve acme_parser' }));
    const confirm = screen.getByText('install it signed').closest('button');
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('type acme_parser to confirm Approve acme_parser'), { target: { value: 'acme_parser' } });
    hub.proposals = [{ ...row, status: 'installed', can_decide: false }];
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('acme_parser · installed'));

    const [[url, options]] = calls('/decision');
    expect(url).toBe(`/api/acquisition/proposals/${PID}/decision`);
    expect(JSON.parse(options.body)).toEqual({ approve: true, package_hash: HASH });
    expect(options.headers['X-Admin-Token']).toBe('owner-token');
    await screen.findByText('nothing is waiting');
    expect(calls('/api/acquisition/status').length).toBeGreaterThan(1);      // the installed list is read again
  });

  it('rejects after a second press', async () => {
    hub.decision = () => reply({ status: 'rejected', name: 'acme_parser' });
    render(<AcquisitionPanel />);
    await readIt();
    fireEvent.click(screen.getByRole('button', { name: 'Reject acme_parser' }));
    expect(calls('/decision')).toHaveLength(0);
    fireEvent.click(screen.getByText('confirm reject', { exact: false }));
    await waitFor(() => expect(calls('/decision')).toHaveLength(1));
    expect(JSON.parse(calls('/decision')[0][1].body).approve).toBe(false);
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('acme_parser · rejected'));
  });

  it('says why an answer was refused and keeps the request open', async () => {
    hub.decision = () => reply({ status: 'refused', reason: 'proposal_changed' }, 409);
    render(<AcquisitionPanel />);
    await readIt();
    fireEvent.click(screen.getByRole('button', { name: 'Reject acme_parser' }));
    fireEvent.click(screen.getByText('confirm reject', { exact: false }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/not done · the package is not the one you read/));
    expect(screen.getByRole('button', { name: 'Close acme_parser' })).toBeTruthy();
  });

  it('shows the reason of the Action Kernel when it denied the answer', async () => {
    const detail = 'the Action Kernel refused it: loop circuit breaker tripped (runaway). Nothing was queued.';
    hub.decision = () => reply({ status: 'refused', reason: 'approval_queue_refused', detail }, 409);
    render(<AcquisitionPanel />);
    await readIt();
    fireEvent.click(screen.getByRole('button', { name: 'Reject acme_parser' }));
    fireEvent.click(screen.getByText('confirm reject', { exact: false }));
    await waitFor(() => expect(screen.getByText(`not done · ${detail}`)).toBeTruthy());
  });

  it('creates the signing key a hub does not have yet, once the owner confirms', async () => {
    hub.signing_key = false;
    render(<AcquisitionPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'create signing key' }));
    expect(calls('/signing-key')).toHaveLength(0);
    fireEvent.click(screen.getByText('confirm create signing key', { exact: false }));
    await waitFor(() => expect(screen.queryByText(/This hub has none yet/)).toBeNull());
    expect(calls('/signing-key')).toHaveLength(1);
  });

  it('names the way back to a lost signing key and does not offer to make another', async () => {
    hub.signing_key = false;
    hub.lost = 'the key is missing. Put the folder /data/acquisition/signing back';
    hub.packages = [{ name: 'acme_parser', version: '0.1.0', status: 'active', confidence: 0 }];
    hub.decision = () => reply({ status: 'refused', reason: 'signing_store_unavailable', needs: [hub.lost] }, 503);
    render(<AcquisitionPanel />);
    expect((await screen.findByText(hub.lost)).getAttribute('role')).toBe('alert');
    expect(screen.queryByRole('button', { name: 'create signing key' })).toBeNull();
    await readIt();
    fireEvent.click(screen.getByRole('button', { name: 'Reject acme_parser' }));
    fireEvent.click(screen.getByText('confirm reject', { exact: false }));
    await waitFor(() => expect(screen.getByText(`not done · ${hub.lost}`)).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Rollback acme_parser' }));
    await waitFor(() => expect(screen.getByText(`refused · ${hub.lost}`)).toBeTruthy());
  });
});
