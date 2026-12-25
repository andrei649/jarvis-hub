/* H176 — Settings → Gateways: start a hub over SSH, update one or all, and follow it. */
import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { GATEWAY_STRINGS } from '../gateway-strings';
import { stringProblems } from '../frame/strings';
import { GatewaysPanel } from '../panels/gateways';

const ID = 'gw_0123456789abcdef';
const NEW = 'b'.repeat(40);
const LEGS = [{ name: 'reach', ok: true, code: 'ok', message: '' }, { name: 'sign_in', ok: true, code: 'ok', message: '' }];
const LOCAL_ROW = { id: 'local', kind: 'local', label: 'This hub', built_in: true, address: '', tested: true, can_be_primary: true };
const PLAN = { from: 'a'.repeat(40), to: NEW, from_version: '1.4.0', to_version: '1.5.0', ref: NEW, commit_count: 3,
  commits: [{ sha: 'bbbbbbbbbbbb', subject: 'Newer things' }], migrations: true, dependencies: false, can_apply: true, refused: [], fetch: 'ok' };
const UPDATE = { id: 'u', gateway: ID, label: 'Box', to: NEW, from: PLAN.from, to_version: '1.5.0', from_version: '1.4.0', task_id: 7,
  phase: 'waiting', step: '', result: null, code: '', message: '', paused: false, trouble: null, restored: [], started_at: 1 };
let box: any;
let updates: any[];
let plan: any;
let answers: Record<string, [number, unknown]>;
let calls: { method: string; path: string; body: any }[];
const reload = vi.fn();
const pushState = vi.fn();

beforeEach(() => {
  localStorage.clear(); sessionStorage.clear(); reload.mockClear(); pushState.mockClear();
  calls = []; updates = []; answers = {}; plan = PLAN;
  box = { id: ID, kind: 'ssh', label: 'Box', built_in: false, address: 'nerva@box.example', tested: true, can_be_primary: true, revision: 1,
    token_set: true, header_names: [], test: { ok: true, legs: LEGS },
    ssh: { host: 'box.example', user: 'nerva', port: 22, hub_port: 8080, identity_file: '', host_key: '', hub_dir: '~/nerva', profile: '' } };
  vi.stubGlobal('location', { origin: window.location.origin, href: window.location.href, hostname: window.location.hostname,
    protocol: window.location.protocol, pathname: window.location.pathname, search: '', reload });
  vi.spyOn(window.history, 'pushState').mockImplementation(pushState);
  vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, path, body });
    const at = `${method} ${path}`;
    const said = answers[at];
    if (said) return Response.json(said[1], { status: said[0] });
    if (at === 'GET /api/gateways/updates') return Response.json({ updates });
    if (at === `POST /api/gateways/${ID}/update/check`) return Response.json({ plan });
    if (at === `POST /api/gateways/${ID}/update`) { updates = [UPDATE]; return Response.json({ update: UPDATE }, { status: 202 }); }
    if (at === `POST /api/gateways/${ID}/start`) return Response.json({ state: 'started', ok: true, legs: LEGS, gateway: box });
    if (at === `POST /api/gateways/${ID}/update/follow`) { updates = [{ ...updates[0], paused: false, trouble: null }]; return Response.json({ update: updates[0] }); }
    return Response.json({ gateways: [LOCAL_ROW, box], primary: 'local', launch_mode: 'primary', last_used: 'local', damaged: false, quarantined: [] });
  });
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const row = () => screen.findByRole('region', { name: 'Box' });
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const wrote = () => calls.filter((c) => c.method !== 'GET');

it('has every sentence in both languages', () => { expect(stringProblems(GATEWAY_STRINGS)).toEqual([]); });

it('shows what an update changes, asks for exactly that commit, and leads to the approval on that hub', async () => {
  render(<GatewaysPanel />);
  const box_ = await row();
  press('Check for an update: Box');
  const shown = await screen.findByRole('group', { name: 'What an update changes: Box' });
  expect(shown.textContent).toContain(`From 1.4.0 (${'a'.repeat(12)}) to 1.5.0 (${'b'.repeat(12)}). Commits: 3.`);
  expect(shown.textContent).toContain('Newer things');
  expect(shown.textContent).toContain('That hub makes a backup first.');
  press('Ask for the update: Box');
  await waitFor(() => expect(box_.textContent).toContain('waiting for your approval on that hub.'));
  expect(wrote().slice(-1)[0]).toEqual({ method: 'POST', path: `/api/gateways/${ID}/update`, body: { to: NEW } });
  expect(screen.queryByRole('button', { name: 'Ask for the update: Box' })).toBeNull();

  press('Open its approvals: Box');
  await waitFor(() => expect(reload).toHaveBeenCalled());
  expect(pushState).toHaveBeenCalledWith(null, '', '/v2/console/decision-inbox?card=7');
  expect(JSON.parse(sessionStorage.getItem('nerva.gateway')!)).toEqual({ id: ID, label: 'Box' });
});

it('does not offer an update that hub would refuse, and says why', async () => {
  plan = { ...PLAN, can_apply: false, refused: ['no_trust_configured'], fetch: 'failed' };
  render(<GatewaysPanel />);
  await row();
  press('Check for an update: Box');
  expect((await screen.findByRole('alert')).textContent).toContain('No trusted signing key or commit is set on it.');
  expect(screen.getByText(/could not look for new commits/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Ask for the update/ })).toBeNull();
});

it('follows an update to its end, with one line for each other hub of that installation', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  updates = [{ ...UPDATE, phase: 'updating' }];
  render(<GatewaysPanel />);
  const box_ = await row();
  await waitFor(() => expect(box_.textContent).toContain('under way on that hub'));
  updates = [{ ...UPDATE, phase: 'done', result: 'partial', code: 'not_restored', restored: [
    { gateway: ID, label: 'Box', state: 'restored', message: '' }, { gateway: 'gw_1', label: 'Work', state: 'restored', message: '' },
    { gateway: 'gw_2', label: 'Lab', state: 'failed', message: 'It did not come back.' }] }];
  await vi.advanceTimersByTimeAsync(4100);
  await waitFor(() => expect(box_.textContent).toContain('not every hub of that installation runs it yet'));
  expect(within(box_).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
    'Work: runs the new code.', 'Lab: not on the new code yet. It did not come back.']);
  const looks = () => calls.filter((c) => c.path === '/api/gateways/updates').length;
  const before = looks();
  await vi.advanceTimersByTimeAsync(20000);
  expect(looks()).toBe(before);   // a finished update is not looked at again
});

it('says why it stopped looking and looks again when asked', async () => {
  updates = [{ ...UPDATE, phase: 'updating', paused: true, trouble: { code: 'ssh_host_key_changed', message: 'x' } }];
  render(<GatewaysPanel />);
  const box_ = await row();
  await waitFor(() => expect(box_.textContent).toContain('shows another host key than the one trusted here'));
  press('Check again: Box');
  await waitFor(() => expect(box_.textContent).not.toContain('another host key'));
  expect(wrote().map((c) => c.path)).toEqual([`/api/gateways/${ID}/update/follow`]);
});

it('starts a hub only where its folder is saved', async () => {
  const first = render(<GatewaysPanel />);
  await row();
  press('Start: Box');
  expect((await screen.findByText('Started. It keeps running there after you disconnect.'))).toBeTruthy();
  first.unmount();
  box = { ...box, ssh: { ...box.ssh, hub_dir: '' } };
  render(<GatewaysPanel />);
  await row();
  expect(screen.queryByRole('button', { name: 'Start: Box' })).toBeNull();
});

it('updates all hubs and shows one line for each', async () => {
  answers['POST /api/gateways/updates'] = [202, { results: [
    { gateway: ID, label: 'Box', state: 'asked', code: '', message: '' },
    { gateway: 'gw_1', label: 'Work', state: 'together', code: 'together', message: 'x', together_with: 'Box' },
    { gateway: 'gw_2', label: 'Lab', state: 'failed', code: 'gateway_unreachable', message: 'x' },
    { gateway: 'local', label: 'This hub', state: 'up_to_date', code: '', message: '' }] }];
  render(<GatewaysPanel />);
  await row();
  press('Update all');
  const all = screen.getByRole('region', { name: 'Update all' });
  await waitFor(() => expect(within(all).getAllByRole('listitem').map((li) => li.textContent!.replace(/\s+/g, ' '))).toEqual([
    'Box: asked. It waits for your approval there.', 'Work: updated together with Box.',
    'Lab: could not be asked. The hub does not answer.', 'This hub: up to date.']));
});

it('fills the form in from the SSH settings, and sends the folder and the profile', async () => {
  answers['GET /api/gateways/ssh-hosts'] = [200, { hosts: [
    { name: 'lab', host: 'lab.example', user: 'nerva', port: 2222, identity_file: '~/.ssh/lab', usable: true },
    { name: 'inner', host: 'inner', user: '', port: 22, identity_file: '', usable: false }] }];
  answers['POST /api/gateways'] = [201, { gateway: box }];
  render(<GatewaysPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'Add a gateway' }));
  expect(calls.some((c) => c.path === '/api/gateways/ssh-hosts')).toBe(false);
  fireEvent.click(screen.getByRole('radio', { name: /Through SSH/ }));
  const pick = await screen.findByLabelText('Fill in from your SSH settings');
  expect((within(pick).getByRole('option', { name: /^inner/ }) as HTMLOptionElement).disabled).toBe(true);
  fireEvent.change(pick, { target: { value: 'lab' } });
  fireEvent.change(screen.getByLabelText('Folder of Nerva on that machine (optional)'), { target: { value: '~/nerva' } });
  fireEvent.change(screen.getByLabelText('Profile there (optional)'), { target: { value: 'work' } });
  press('Save');
  await waitFor(() => expect(wrote()).toHaveLength(1));
  expect(wrote()[0].body).toEqual({ kind: 'ssh', label: 'lab', headers: [], ssh: { host: 'lab.example', user: 'nerva', port: 2222,
    hub_port: 8080, identity_file: '~/.ssh/lab', host_key: '', hub_dir: '~/nerva', profile: 'work' } });
});
