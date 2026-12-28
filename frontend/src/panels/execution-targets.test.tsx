/* H219 — the page that says where terminal commands run and lets the owner choose it. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClock } from '../clock';
import { CONSOLE_PANELS } from '../console-routes';
import { ExecutionTargetsPanel, type Target } from './execution-targets';

const HERE: Target = { name: 'local-host', backend: 'local', usable: true, enabled: true, chosen: true, why: null, last_used: null };
const BOX: Target = { name: 'isolated-sandbox', backend: 'docker', usable: true, enabled: true, chosen: false, why: null, last_used: '2026-12-28T10:00:00+00:00' };
const PI: Target = { name: 'pi-house', backend: 'ssh', usable: false, enabled: true, chosen: false, last_used: null,
  why: { code: 'flags', needs: ['NERVA_TERMINAL_SSH_HOST'], said: "Set NERVA_TERMINAL_SSH_HOST to 1 in the hub's .env and start the hub again." } };
let targets: Target[];
let missing: string | null;
let sent: [string, string, unknown][];
let refuse: { status: number; body: unknown } | null;

beforeEach(() => {
  targets = [HERE, BOX, PI].map((t) => ({ ...t }));
  missing = null; sent = []; refuse = null;
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const { pathname } = new URL(String(input), 'http://hub.test');
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (method !== 'GET') sent.push([method, pathname, body]);
    if (refuse && method !== 'GET') return new Response(JSON.stringify(refuse.body), { status: refuse.status });
    if (pathname.endsWith('/chosen')) targets = targets.map((t) => ({ ...t, chosen: t.name === body.target }));
    if (/\/targets\/./.test(pathname)) {
      targets = targets.map((t) => (pathname.endsWith(`/${t.name}`) ? { ...t, enabled: body.enabled, usable: body.enabled,
        why: body.enabled ? null : { code: 'switched_off', needs: [], said: 'You switched it off.' } } : t));
    }
    const answer = pathname.endsWith('/try') ? { ok: true, task_id: 12 } : { targets, chosen: 'x', saved: true, missing };
    return new Response(JSON.stringify(answer), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); resetClock(); document.documentElement.lang = 'en'; });

const row = (name: string) => screen.findByTestId(`target-${name}`);

describe('Execution targets', () => {
  it('shows each target, what keeps commands from one, and which one they go to', async () => {
    render(<ExecutionTargetsPanel />);
    expect(within(await row('local-host')).getByText('commands run here')).toBeTruthy();
    expect(within(await row('isolated-sandbox')).getByText(/a container on this computer.*last command/)).toBeTruthy();
    const pi = within(await row('pi-house'));
    expect(pi.getByText('cannot run')).toBeTruthy();
    expect(pi.getByText(/Set NERVA_TERMINAL_SSH_HOST to 1/)).toBeTruthy();
    expect((pi.getByRole('button', { name: 'use pi-house' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('chooses a target, and says that a waiting request keeps its own', async () => {
    render(<ExecutionTargetsPanel />);
    fireEvent.click(within(await row('isolated-sandbox')).getByRole('button', { name: 'use isolated-sandbox' }));
    expect((await screen.findByRole('status')).textContent).toContain('Commands run on isolated-sandbox from now on. A request that waits already keeps');
    expect(sent).toEqual([['PUT', '/api/environments/chosen', { target: 'isolated-sandbox' }]]);
    await waitFor(async () => expect(within(await row('isolated-sandbox')).getByText('commands run here')).toBeTruthy());
    fireEvent.click(within(await row('isolated-sandbox')).getByRole('button', { name: 'try it…' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Request 12 waits in Approvals.'));
  });

  it('switches the chosen target off and warns that commands are refused', async () => {
    render(<ExecutionTargetsPanel />);
    fireEvent.click(within(await row('local-host')).getByRole('button', { name: 'switch off local-host' }));
    expect(await screen.findByText(/Commands would go to local-host, which can run nothing now/)).toBeTruthy();
    expect(sent).toEqual([['PUT', '/api/environments/targets/local-host', { enabled: false }]]);
    expect(within(await row('local-host')).getByText('You switched it off.')).toBeTruthy();
  });

  it('says in the words of the hub why a change was not made', async () => {
    refuse = { status: 503, body: { ok: false, reason: 'audit_unavailable', detail: 'The change could not be written to the audit log, so it was not made.' } };
    render(<ExecutionTargetsPanel />);
    fireEvent.click(within(await row('isolated-sandbox')).getByRole('button', { name: 'use isolated-sandbox' }));
    expect((await screen.findByRole('alert')).textContent).toBe('The change could not be written to the audit log, so it was not made.');
  });

  it('says when the chosen target is gone', async () => {
    targets = targets.map((t) => ({ ...t, chosen: false })); missing = 'attic';
    render(<ExecutionTargetsPanel />);
    expect((await screen.findByRole('alert')).textContent).toContain('The target you chose, attic, is gone.');
  });

  it('is written in Romanian too, and has a page of its own', async () => {
    document.documentElement.lang = 'ro';
    render(<ExecutionTargetsPanel />);
    expect(within(await row('pi-house')).getByText('Pune NERVA_TERMINAL_SSH_HOST pe 1 în .env-ul hub-ului și pornește hub-ul din nou.')).toBeTruthy();
    expect(within(await row('local-host')).getByText('comenzile rulează aici')).toBeTruthy();
    expect(CONSOLE_PANELS.find((p) => p.id === 'execution-targets')?.component).toBe('ExecutionTargetsPanel');
  });
});
