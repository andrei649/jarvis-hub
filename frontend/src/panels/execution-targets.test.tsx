/* H219 — the page that says where terminal commands run and lets the owner choose it. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClock } from '../clock';
import { CONSOLE_PANELS } from '../console-routes';
import { ExecutionTargetsPanel, type Target } from './execution-targets';

const HERE: Target = { name: 'local-host', backend: 'local', usable: true, enabled: true, chosen: true, why: null, last_used: null,
  limits: {}, can_limit: ['timeout_s', 'lifetime_minutes', 'memory_mb', 'processes', 'storage_mb', 'cpus'], cannot: '', session: null };
const BOX: Target = { name: 'isolated-sandbox', backend: 'docker', usable: true, enabled: true, chosen: false, why: null, last_used: '2026-12-28T10:00:00+00:00',
  limits: {}, can_limit: ['timeout_s', 'cpus', 'memory_mb', 'processes', 'storage_mb', 'lifetime_minutes', 'session'], cannot: '', session: null };
const PI: Target = { name: 'pi-house', backend: 'ssh', usable: false, enabled: true, chosen: false, last_used: null,
  limits: {}, can_limit: ['timeout_s'], cannot: '', session: null,
  why: { code: 'flags', needs: ['NERVA_TERMINAL_SSH_HOST'], said: "Set NERVA_TERMINAL_SSH_HOST to 1 in the hub's .env and start the hub again." } };
const RANGES = { timeout_s: [1, 600], lifetime_minutes: [1, 1440], cpus: [1, 64], memory_mb: [16, 1048576], processes: [2, 4096], storage_mb: [1, 1048576] };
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
    if (pathname.endsWith('/session/end')) {
      targets = targets.map((t) => (t.session ? { ...t, session: body.files ? null : { ...t.session, state: 'ended' } } : t));
    } else if (/\/targets\/./.test(pathname) && body.limits) {
      targets = targets.map((t) => (pathname.endsWith(`/${t.name}`) ? { ...t, limits: body.limits } : t));
    } else if (/\/targets\/./.test(pathname)) {
      targets = targets.map((t) => (pathname.endsWith(`/${t.name}`) ? { ...t, enabled: body.enabled, usable: body.enabled,
        why: body.enabled ? null : { code: 'switched_off', needs: [], said: 'You switched it off.' } } : t));
    }
    const answer = pathname.endsWith('/try') ? { ok: true, task_id: 12 } : { targets, chosen: 'x', saved: true, missing, ranges: RANGES, session_minutes: 480 };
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

  it('offers each target the limits it can hold, and saves them', async () => {
    render(<ExecutionTargetsPanel />);
    fireEvent.click(within(await row('pi-house')).getByRole('button', { name: 'set the limits of pi-house' }));
    const pi = within(screen.getByRole('form', { name: 'limits of pi-house' }));
    expect(pi.getAllByRole('spinbutton')).toHaveLength(1);
    expect(pi.getByText('The hub can hold only the time there.')).toBeTruthy();
    fireEvent.click(within(await row('local-host')).getByRole('button', { name: 'set the limits of local-host' }));
    const here = within(screen.getByRole('form', { name: 'limits of local-host' }));
    expect(here.queryByRole('checkbox')).toBeNull();
    expect(here.getByText(/not one that works around them/)).toBeTruthy();
    fireEvent.change(here.getByLabelText('memory, in MB'), { target: { value: '512' } });
    fireEvent.click(here.getByRole('button', { name: 'save the limits' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('The limits of local-host are saved.'));
    expect(sent).toEqual([['PUT', '/api/environments/targets/local-host', { limits: { memory_mb: 512 } }]]);
    expect(within(await row('local-host')).getByText('Limits: memory, in MB: 512')).toBeTruthy();
    expect(screen.queryByRole('form')).toBeNull();
  });

  it('keeps a container between commands, and ends its session with its files or without', async () => {
    targets[1].session = { state: 'running', ends_at: 1_798_450_000, containers: 2, bytes: 3_145_728 };
    const ask = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true);
    render(<ExecutionTargetsPanel />);
    const box = within(await row('isolated-sandbox'));
    expect(box.getByText(/Its container runs; the session ends at .* · 3\.0 MB of files/)).toBeTruthy();
    fireEvent.click(box.getByRole('button', { name: 'set the limits of isolated-sandbox' }));
    const form = within(screen.getByRole('form', { name: 'limits of isolated-sandbox' }));
    expect(form.queryByLabelText('files, in MB')).toBeNull();
    fireEvent.click(form.getByRole('checkbox', { name: /Keep a session/ }));
    fireEvent.change(form.getByLabelText('files, in MB'), { target: { value: '200' } });
    fireEvent.click(form.getByRole('button', { name: 'save the limits' }));
    await waitFor(() => expect(sent[sent.length - 1]).toEqual(['PUT', '/api/environments/targets/isolated-sandbox', { limits: { session: true, storage_mb: 200 } }]));
    fireEvent.click(await screen.findByRole('button', { name: 'end the container' }));
    expect(await screen.findByText('The container is ended. Its files are still there.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'remove the files…' }));
    expect(sent[sent.length - 1]).toEqual(['POST', '/api/environments/targets/isolated-sandbox/session/end', { files: false }]);      // not without a yes
    fireEvent.click(screen.getByRole('button', { name: 'remove the files…' }));
    expect(await screen.findByText('The session is over and its files are removed.')).toBeTruthy();
    expect(ask).toHaveBeenCalledTimes(2);
    ask.mockRestore();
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
