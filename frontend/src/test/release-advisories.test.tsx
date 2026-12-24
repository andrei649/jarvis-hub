// @ts-nocheck
/* H500 — the security posture panel lists the known-compromised releases this machine has,
   with their steps, and acknowledges exactly the row shown. fetch is mocked with the shape
   GET /api/security/posture returns (tests/test_h500_posture_hud.py). */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { PosturePanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

const row = {
  id: 'litellm-2026-03', title: 'litellm 1.82.7 and 1.82.8 on PyPI carried a credential stealer',
  package: 'litellm', version: '1.82.7', surface: 'mcp', origin: 'office tools', where: 'MCP server office tools',
  severity: 'critical', published: '2026-03-24', url: 'https://docs.litellm.ai/blog/security-update-march-2026',
  summary: 'Both releases were uploaded from a compromised account.',
  remediation: ['Stop the hub and take the pin out.', 'Rotate every credential this machine holds.'],
  acknowledged: false, ack: 'nerva doctor --ack litellm-2026-03',
};
const installed = { ...row, surface: 'installed', origin: '', where: "the hub's packages" };
const advisories = (over = {}) => ({ status: 'warn', checked: ['litellm-2026-03', 'mistralai-2026-05'], hits: [],
  unacknowledged: 0, errors: [], ...over });
const ok = (payload) => ({ ok: true, status: 200, json: async () => payload });
const show = (value) => { global.fetch = vi.fn(async () => ok({ advisories: value })); render(<PosturePanel />); };
const section = () => screen.findByRole('region', { name: 'Known-compromised releases' });

describe('PosturePanel — known-compromised releases', () => {
  it('names each release, where it is and what to do, and keeps the row after the acknowledgement', async () => {
    const acked = new Set();
    global.fetch = vi.fn(async (url, options) => {
      if (options?.method === 'POST') { acked.add(JSON.parse(options.body).surface); return ok({ status: 'acknowledged' }); }
      return ok({ advisories: advisories({ hits: [installed, row].map((r) => ({ ...r, acknowledged: acked.has(r.surface) })) }) });
    });
    render(<PosturePanel />);
    const view = within(await section());
    expect(view.getByText('2 found')).toBeTruthy();
    expect(view.getByText("installed in the hub's packages")).toBeTruthy();
    expect(view.getByText('pinned by MCP server office tools')).toBeTruthy();
    expect(view.getAllByText('Rotate every credential this machine holds.')).toHaveLength(2);
    expect(view.getAllByRole('link', { name: /incident report/ })[0].getAttribute('href')).toBe(row.url);

    fireEvent.click(view.getByRole('button', { name: 'Stop the start-up warning for litellm==1.82.7, MCP server office tools' }));

    await view.findByText(/Acknowledged: no warning at start/);
    const posts = global.fetch.mock.calls.filter(([, options]) => options?.method === 'POST');
    expect(posts).toHaveLength(1);
    expect(String(posts[0][0])).toContain('/api/security/advisories/ack');
    expect(JSON.parse(posts[0][1].body)).toEqual({ id: row.id, package: 'litellm', version: '1.82.7',
      surface: 'mcp', origin: 'office tools' });
    expect(view.getAllByTestId('release-advisory')).toHaveLength(2);
    expect(view.getAllByRole('button')).toHaveLength(1);              // the other row still warns
  });

  it('shows the hub\'s refusal and keeps the warning', async () => {
    global.fetch = vi.fn(async (_, options) => options?.method === 'POST'
      ? { ok: false, status: 409, json: async () => ({ error: 'That release is no longer there; reload the posture.' }) }
      : ok({ advisories: advisories({ hits: [row] }) }));
    render(<PosturePanel />);
    const view = within(await section());
    fireEvent.click(view.getByRole('button'));
    expect((await view.findByRole('alert')).textContent).toContain('no longer there');
    expect(view.getByText('The hub warns about this in its log at every start.')).toBeTruthy();
  });

  it('says none found only for a complete check', async () => {
    show(advisories({ status: 'ok' }));
    const view = within(await section());
    expect(view.getByText('none found')).toBeTruthy();
    expect(view.queryByRole('alert')).toBeNull();
    expect(view.getByText(/Checked against the 2 incidents/)).toBeTruthy();
    expect(view.getByText(/names no exact version is not judged/)).toBeTruthy();
  });

  it.each([
    ['a list it could not read', { status: 'unknown', errors: [{ surface: 'mcp', reason: 'configuration_unavailable' }] }],
    ['a check that did not run', { status: 'unknown', checked: [], unacknowledged: null }],
    ['a status it does not know', { status: 'later' }],
  ])('shows unknown for %s, never none found', async (_, over) => {
    show(advisories(over));
    const view = within(await section());
    expect(view.getByText('unknown')).toBeTruthy();
    expect(view.queryByText('none found')).toBeNull();
    expect(view.getByRole('alert').textContent).toContain('could not be checked');
  });

  it('never links a report that is not https', async () => {
    show(advisories({ hits: [{ ...row, url: 'javascript:alert(1)' }] }));
    expect(within(await section()).queryByRole('link')).toBeNull();
  });
});
