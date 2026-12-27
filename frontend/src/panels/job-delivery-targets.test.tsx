/* H146 / H199 — "Deliver to": a job's channels are ticked from the ones the hub has, never
   typed. `fetch` is mocked, so the bodies below are the ones the hub receives. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { webcrypto } from 'node:crypto';
import { JobsPanel } from './jobs';

HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };

const TARGETS = [
  { id: 'telegram', label: 'Telegram', ready: true, reason: null },
  { id: 'voice', label: 'Voice', ready: false, reason: 'Speech output is not running on this hub.' },
  { id: 'web', label: 'Web', ready: true, reason: 'Reaches only the browser windows open when the job runs.' },
];
const JOB = { id: 'abc123abc123', name: 'stand-up', schedule_text: 'every day at 9', cron: '0 9 * * *',
  action: { type: 'remind', message: 'Stand up' }, enabled: true, paused_reason: null, runnable: true, options: {} };
const BLUEPRINTS = { blueprints: [{ id: 'reminder', title: 'Reminder', description: 'A fixed message.',
  schedule_text: 'every day at 9:00', action: { type: 'remind', message: '' }, params: ['schedule_text', 'message'] }] };
type Call = { method: string; path: string; body: any };

function hub({ targets = TARGETS as unknown, jobs = [] as unknown[], routes = [] as unknown[],
  deliveries = [] as unknown[] } = {}): Call[] {
  const calls: Call[] = [];
  global.fetch = vi.fn().mockImplementation((url, init) => {
    const method = init?.method ?? 'GET', path = String(url);
    calls.push({ method, path, body: init?.body ? JSON.parse(init.body) : null });
    const reply = path.includes('/api/jobs/doctor') ? { toolsets: [], problems: [], delivery_targets: targets, delivery_routes: routes }
      : path.includes('/api/jobs/deliveries') ? { deliveries, next_before: null }
      : path.includes('/api/jobs/blueprints') ? BLUEPRINTS
      : method === 'GET' && path.endsWith('/api/jobs') ? { jobs, scheduler: { alive: true } } : { ok: true, job: JOB };
    return Promise.resolve({ ok: true, status: 200, json: async () => reply });
  }) as typeof fetch;
  return calls;
}
const box = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
const mode = (value: string) => fireEvent.change(screen.getByLabelText(/^(?:delivery mode|modul livrării)$/), { target: { value } });
const saved = async (calls: Call[], method: string) => {
  await waitFor(() => expect(calls.some(c => c.method === method)).toBe(true));
  return calls.find(c => c.method === method)!.body.options;
};
async function customJob() {
  render(<JobsPanel />);
  await screen.findByText(/^(?:Reminder|Memento)$/);
  fireEvent.click(screen.getByText(/^(?:custom job|sarcină proprie)$/));
  fireEvent.change(screen.getByLabelText(/^(?:job name|numele sarcinii)$/), { target: { value: 'Stretch' } });
  fireEvent.change(screen.getByLabelText(/^(?:job message|mesajul sarcinii)$/), { target: { value: 'Walk' } });
}

let lang = '';
beforeEach(() => {
  localStorage.clear(); sessionStorage.clear(); lang = document.documentElement.lang;
  Object.defineProperty(globalThis.crypto, 'subtle', { configurable: true, value: webcrypto.subtle });
});
afterEach(() => { document.documentElement.lang = lang; });

it('chooses connected delivery targets by name', async () => {
  const calls = hub();
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('deliver to Telegram').checked).toBe(true));
  expect(box('deliver to Voice').disabled).toBe(true);
  expect(screen.getByText('Speech output is not running on this hub.')).toBeTruthy();
  fireEvent.click(box('deliver to Web'));
  fireEvent.click(screen.getByText('create job'));
  expect(await saved(calls, 'POST')).toEqual({ deliver: ['telegram', 'web'] });
});

it('keeps an empty choice as run history only, never as the default channel', async () => {
  const calls = hub();
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('deliver to Telegram').disabled).toBe(false));
  fireEvent.click(box('deliver to Telegram'));
  expect(screen.getByText('Nothing is ticked: the result stays in run history.')).toBeTruthy();
  fireEvent.click(screen.getByText('create job'));
  expect(await saved(calls, 'POST')).toEqual({ deliver: [] });
});

it('arms a template with the chosen target', async () => {
  const calls = hub();
  render(<JobsPanel />);
  fireEvent.click(await screen.findByText(/^(?:Reminder|Memento)$/));
  fireEvent.change(screen.getByLabelText('message'), { target: { value: 'Water' } });
  mode('channels');
  await waitFor(() => expect(box('deliver to Web').disabled).toBe(false));
  fireEvent.click(box('deliver to Web'));
  fireEvent.click(box('deliver to Telegram'));
  fireEvent.click(screen.getByText('arm'));
  expect(await saved(calls, 'POST')).toEqual({ deliver: ['web'] });
});

it('shows a saved channel that is gone, and drops it only when the owner unticks it', async () => {
  const calls = hub({ jobs: [{ ...JOB, options: { repeat: 2, deliver: ['pager', 'telegram'] } }] });
  render(<JobsPanel />);
  fireEvent.click(await screen.findByText('edit'));
  await waitFor(() => expect(box('deliver to Web').disabled).toBe(false));
  expect(box('deliver to pager').checked).toBe(true);
  expect(screen.getByText('Not connected.')).toBeTruthy();
  // One wrong click can be undone: the name stays on the list after it is unticked.
  fireEvent.click(box('deliver to pager'));
  expect(box('deliver to pager').disabled).toBe(false);
  fireEvent.click(box('deliver to pager'));
  fireEvent.click(box('deliver to Web'));
  fireEvent.click(screen.getByText('save'));
  expect(await saved(calls, 'PATCH')).toEqual({ repeat: 2, deliver: ['telegram', 'pager', 'web'] });
});

it('offers nothing it cannot confirm when no channel is connected', async () => {
  const calls = hub({ targets: [{ id: 'telegram', label: 'Telegram', ready: false, reason: "channel 'telegram' is not connected" }] });
  await customJob();
  expect((await screen.findByText(/Telegram cannot receive results now/)).textContent).toContain('is not connected');
  mode('channels');
  expect(box('deliver to Telegram').checked).toBe(false);
  expect(box('deliver to Telegram').disabled).toBe(true);
  fireEvent.click(screen.getByText('create job'));
  expect(await saved(calls, 'POST')).toEqual({ deliver: [] });
});

it('names the channel a reminder brings itself, and its state', async () => {
  const gone = { id: 'telegram', label: 'Telegram', ready: false, reason: 'gone' };
  const calls = hub({ targets: [gone, ...TARGETS.slice(1)], jobs: [{ ...JOB, action: { ...JOB.action, channel: 'web' } }] });
  render(<JobsPanel />);
  fireEvent.click(await screen.findByText('edit'));
  expect(await screen.findByText('Channel named in the reminder: Web')).toBeTruthy();
  expect(screen.queryByText(/cannot receive results now/)).toBeNull();
  const action = (channel?: string) => fireEvent.change(screen.getByLabelText(`action for ${JOB.id}`),
    { target: { value: JSON.stringify({ ...JOB.action, channel }) } });
  action('voice');
  expect(screen.getByText(/Voice cannot receive results now/).textContent).toContain('Speech output is not running');
  action('pager');
  expect(screen.getByText(/pager cannot receive results now/).textContent).toContain('Not connected.');
  action();
  expect(screen.getByText('Default owner channel')).toBeTruthy();
  expect(screen.getByText(/Telegram cannot receive results now/)).toBeTruthy();
  action('web');
  mode('channels');
  expect(box('deliver to Web').checked).toBe(true);
  fireEvent.click(screen.getByText('save'));
  expect(await saved(calls, 'PATCH')).toEqual({ deliver: ['web'] });
});

it('stops at the eight channels a job can hold', async () => {
  const many = Array.from({ length: 9 }, (_, i) => ({ id: `c${i}`, label: `C${i}`, ready: true, reason: null }));
  hub({ targets: [TARGETS[0], ...many] });
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('deliver to C0').disabled).toBe(false));
  for (let i = 0; i < 7; i += 1) fireEvent.click(box(`deliver to C${i}`));
  expect(box('deliver to C7').disabled).toBe(true);
  fireEvent.click(box('deliver to C0'));
  expect(box('deliver to C7').disabled).toBe(false);
});

it('reads in Romanian', async () => {
  document.documentElement.lang = 'ro';
  hub();
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('livrează către Telegram').checked).toBe(true));
  expect(screen.getByText(/indisponibil/)).toBeTruthy();
});

/* H455 — the chat that asked and every connected channel are choices, and a delivery names its place. */
const ROUTES = [
  { id: 'origin', label: 'Chat that asked', ready: true, reason: 'The Telegram chat you scheduled the job from.' },
  { id: 'all', label: 'Every connected channel', ready: true, reason: 'Each channel that can receive when the job runs.' },
];

it('offers the chat that asked and every connected channel', async () => {
  const calls = hub({ routes: ROUTES });
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('deliver to Every connected channel').disabled).toBe(false));
  fireEvent.click(box('deliver to Telegram'));
  fireEvent.click(box('deliver to Chat that asked'));
  fireEvent.click(box('deliver to Every connected channel'));
  fireEvent.click(screen.getByText('create job'));
  expect(await saved(calls, 'POST')).toEqual({ deliver: ['origin', 'all'] });
});

it('names the two choices in Romanian', async () => {
  document.documentElement.lang = 'ro';
  hub({ routes: ROUTES });
  await customJob();
  mode('channels');
  await waitFor(() => expect(box('livrează către Conversația care a cerut')).toBeTruthy());
  expect(box('livrează către Toate canalele conectate')).toBeTruthy();
});

it('shows where a delivery went and why, and says when an old one did not keep it', async () => {
  const row = { id: 9, job_id: 'abc123abc123', run_id: 3, target: 'origin', status: 'sent', revision: 'r',
    created_at: '2026-10-05', attempts: 1, can_retry: false, can_acknowledge: false, requested: 'origin',
    resolved_from: 'origin_fallback_home', route: 'Telegram, owner chat (the chat that asked was not used: it moved)' };
  hub({ jobs: [JOB], deliveries: [row, { ...row, id: 8, target: 'web', requested: null, resolved_from: 'unknown', route: null }] });
  render(<JobsPanel />);
  fireEvent.click(await screen.findByRole('button', { name: 'deliveries' }));
  expect(await screen.findByText(/Telegram, owner chat \(the chat that asked was not used: it moved\) · home channel, instead of/)).toBeTruthy();
  expect(screen.getByText(/web · route not recorded/)).toBeTruthy();
});
