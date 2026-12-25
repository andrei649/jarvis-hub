/* H175 — the Gateways settings page: add, test, make primary, open, edit and remove. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { GatewaysPanel } from '../panels/gateways';
import { CONSOLE_PANEL_MAP } from '../console-routes';

const ID = 'gw_0123456789abcdef';
const local = { id: 'local', kind: 'local', label: 'This hub', built_in: true, address: '', tested: true, can_be_primary: true };
const LEGS = [{ name: 'reach', ok: true, code: 'ok', message: '' }, { name: 'sign_in', ok: true, code: 'ok', message: '' }];
let hub: any;
let calls: { method: string; path: string; body: any }[];
let refuse: Record<string, [number, unknown]>;

/** The hub's answers, with its rules: untested until tested, and no key ever returned. */
function serve(method: string, path: string, body: any): [number, unknown] {
  const refused = refuse[`${method} ${path}`];
  if (refused) return refused;
  const row = hub.gateways.find((g: any) => path.startsWith(`/api/gateways/${g.id}`));
  if (path === '/api/gateways/launch') hub = { ...hub, launch_mode: body.launch_mode };
  else if (method === 'POST' && path === '/api/gateways') {
    hub = { ...hub, gateways: [...hub.gateways, { id: ID, kind: body.kind, label: body.label, built_in: false, url: body.url, ssh: body.ssh,
      address: body.url || `${body.ssh.user}@${body.ssh.host}`, tested: false, can_be_primary: false, revision: 1,
      token_set: !!body.token, header_names: body.headers.map((h: any) => h.name), test: null }] };
    return [201, { gateway: hub.gateways[1] }];
  } else if (path.endsWith('/test')) {
    const next = { ...row, tested: true, can_be_primary: true, test: { ok: true, legs: LEGS } };
    hub = { ...hub, gateways: hub.gateways.map((g: any) => (g === row ? next : g)) };
    return [200, { ok: true, legs: LEGS, gateway: next }];
  } else if (path.endsWith('/primary')) hub = { ...hub, primary: row.id };
  else if (path.endsWith('/use')) return [200, { gateway: row }];
  else if (method === 'PUT') return [200, { gateway: { ...row, tested: false, revision: 2 } }];
  else if (method === 'DELETE') hub = { ...hub, gateways: [local] };
  return [200, hub];
}

const reload = vi.fn();
beforeEach(() => {
  localStorage.clear(); sessionStorage.clear(); reload.mockClear();
  calls = []; refuse = {};
  hub = { gateways: [local], primary: 'local', launch_mode: 'primary', last_used: 'local', damaged: false, quarantined: [] };
  vi.stubGlobal('location', { origin: window.location.origin, href: window.location.href, hostname: window.location.hostname,
    protocol: window.location.protocol, pathname: window.location.pathname, search: '', reload });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method: init.method || 'GET', path, body });
    const [status, reply] = serve(init.method || 'GET', path, body);
    return Response.json(reply, { status });
  });
});
afterEach(() => { cleanup(); document.documentElement.lang = ''; vi.unstubAllGlobals(); });

const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const wrote = () => calls.filter((c) => c.method !== 'GET');

it('is a page of the desktop settings', () => {
  expect(CONSOLE_PANEL_MAP.get('gateways')).toMatchObject({ component: 'GatewaysPanel', group: 'Admin' });
});

it('adds a remote gateway, tests it, makes it primary and opens the window on it', async () => {
  render(<GatewaysPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a gateway' }));
  type('Name', 'Homelab'); type('Address', 'https://nerva.example.net'); type('Access key', 'synthetic-key');
  press('Add a header'); type('Header name 1', 'X-Edge'); type('Header value 1', 'edge');
  press('Save');
  const row = await screen.findByRole('region', { name: 'Homelab' });
  expect(wrote()).toEqual([{ method: 'POST', path: '/api/gateways', body: { kind: 'remote', label: 'Homelab',
    url: 'https://nerva.example.net', token: 'synthetic-key', headers: [{ name: 'X-Edge', value: 'edge' }] } }]);
  expect(document.body.innerHTML).not.toContain('synthetic-key');
  expect(screen.queryByLabelText('Access key')).toBeNull();

  const primary = () => within(row).getByRole('button', { name: 'Make primary: Homelab' }) as HTMLButtonElement;
  const open = () => within(row).getByRole('button', { name: 'Open: Homelab' }) as HTMLButtonElement;
  expect([primary().disabled, open().disabled]).toEqual([true, true]);
  expect(row.textContent).toContain('Not tested');

  press('Test: Homelab');
  await waitFor(() => expect(row.textContent).toContain('Reach the hub: passed.'));
  expect(row.textContent).toContain('Sign in: passed.');
  await waitFor(() => expect(primary().disabled).toBe(false));
  fireEvent.click(primary());
  await waitFor(() => expect(row.textContent).toContain('Primary'));
  fireEvent.click(open());
  await waitFor(() => expect(reload).toHaveBeenCalled());
  expect(JSON.parse(sessionStorage.getItem('nerva.gateway')!)).toEqual({ id: ID, label: 'Homelab' });
  expect(wrote().map((c) => c.path)).toEqual(['/api/gateways', `/api/gateways/${ID}/test`, `/api/gateways/${ID}/primary`, `/api/gateways/${ID}/use`]);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('synthetic-key');
});

it('adds a gateway through SSH, and one on this computer', async () => {
  render(<GatewaysPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a gateway' }));
  fireEvent.click(screen.getByRole('radio', { name: /Through SSH/ }));
  type('Name', 'Workstation'); type('SSH host', 'box.example'); type('SSH user', 'nerva'); type('SSH port', '2222');
  type('Host key of that machine', 'ssh-ed25519 AAAA');
  press('Save');
  await screen.findByRole('region', { name: 'Workstation' });
  expect(wrote()[0].body).toEqual({ kind: 'ssh', label: 'Workstation', headers: [], ssh: { host: 'box.example', user: 'nerva',
    port: 2222, hub_port: 8080, identity_file: '', host_key: 'ssh-ed25519 AAAA' } });
  press('Add a gateway');
  fireEvent.click(screen.getByRole('radio', { name: /On this computer/ }));
  type('Name', 'Second'); type('Address', 'http://127.0.0.1:8081');
  press('Save');
  await waitFor(() => expect(wrote().slice(-1)[0].body).toEqual({ kind: 'local', label: 'Second', url: 'http://127.0.0.1:8081', headers: [] }));
});

it('shows why a test failed and why a save was refused, in the owner\'s language', async () => {
  document.documentElement.lang = 'ro';
  hub.gateways.push({ id: ID, kind: 'remote', label: 'Homelab', built_in: false, url: 'https://nerva.example.net', address: 'https://nerva.example.net',
    tested: false, can_be_primary: false, revision: 3, token_set: true, header_names: ['X-Edge'],
    test: { ok: false, legs: [LEGS[0], { name: 'sign_in', ok: false, code: 'access_refused', message: 'x' }] } });
  render(<GatewaysPanel />);
  const row = await screen.findByRole('region', { name: 'Homelab' });
  expect(row.textContent).toContain('Autentificare: nereușit. Hub-ul refuză cheia de acces.');
  press('Modifică: Homelab');
  refuse[`PUT /api/gateways/${ID}`] = [409, { error: 'duplicate_label', message: 'x' }];
  type('Nume', 'Altul');
  press('Salvează');
  expect((await screen.findByRole('alert')).textContent).toBe('Există deja un gateway cu acest nume.');
  // What was saved is only named: an unchanged key and header are kept, not resent.
  expect(wrote()[0].body).toEqual({ expected_revision: 3, label: 'Altul', url: 'https://nerva.example.net', headers: [{ name: 'X-Edge' }] });
  expect((screen.getByLabelText('Nume') as HTMLInputElement).value).toBe('Altul');
});

it('keeps a primary whose test failed, and says where new windows open meanwhile', async () => {
  hub.gateways.push({ id: ID, kind: 'remote', label: 'Homelab', built_in: false, url: 'https://nerva.example.net', address: 'https://nerva.example.net',
    tested: false, can_be_primary: false, revision: 1, header_names: [],
    test: { ok: false, legs: [{ name: 'reach', ok: false, code: 'gateway_unreachable', message: '' }] } });
  hub.primary = ID;
  render(<GatewaysPanel />);
  const row = await screen.findByRole('region', { name: 'Homelab' });
  expect(row.textContent).toContain('Primary');
  expect(row.textContent).toContain('New windows open this hub until this gateway passes a test again.');
  press('Test: Homelab');
  await waitFor(() => expect(row.textContent).not.toContain('New windows open this hub'));
  expect(row.textContent).toContain('Primary');
});

it('says that the emergency stop is why a test was not made', async () => {
  hub.gateways.push({ id: ID, kind: 'remote', label: 'Homelab', built_in: false, url: 'https://nerva.example.net', address: 'https://nerva.example.net',
    tested: true, can_be_primary: true, revision: 1, header_names: [], test: { ok: true, legs: LEGS } });
  refuse[`POST /api/gateways/${ID}/test`] = [409, { error: 'gateway_stopped', message: 'x' }];
  render(<GatewaysPanel />);
  await screen.findByRole('region', { name: 'Homelab' });
  press('Test: Homelab');
  expect((await screen.findByRole('alert')).textContent).toContain("This hub's emergency stop is on");
});

it('removes a gateway after a second click, and never offers that for this hub', async () => {
  hub.gateways.push({ id: ID, kind: 'local', label: 'Second', built_in: false, address: 'http://127.0.0.1:8081', url: 'http://127.0.0.1:8081',
    tested: true, can_be_primary: true, revision: 1, header_names: [], test: { ok: true, legs: LEGS } });
  localStorage.setItem(`gw:${ID}:draft`, 'x');
  render(<GatewaysPanel />);
  await screen.findByRole('region', { name: 'Second' });
  expect(within(screen.getByRole('region', { name: 'This hub' })).queryByRole('button', { name: /Remove|Edit/ })).toBeNull();
  press('Remove: Second');
  expect(wrote()).toEqual([]);
  press('Remove it');
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Second' })).toBeNull());
  expect(wrote()).toMatchObject([{ method: 'DELETE', path: `/api/gateways/${ID}` }]);
  expect(localStorage.getItem(`gw:${ID}:draft`)).toBeNull();
});

it('chooses what new windows open on, and says when saved entries were set aside', async () => {
  hub = { ...hub, damaged: true, quarantined: [{ label: 'Old box', reason: 'Its kind is unknown.' }] };
  render(<GatewaysPanel />);
  fireEvent.click(await screen.findByRole('radio', { name: 'the last one used' }));
  await waitFor(() => expect(wrote()).toEqual([{ method: 'PUT', path: '/api/gateways/launch', body: { launch_mode: 'last_used' } }]));
  expect(screen.getByRole('alert').textContent).toContain('.corrupt');
  expect(screen.getByRole('note').textContent).toContain('Old box (Its kind is unknown.)');
});
