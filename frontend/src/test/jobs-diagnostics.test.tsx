import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { JobsPanel } from '../panels/jobs';
import { showStamp } from '../clock';

const job = {id: 'job-42', name: 'Daily summary', enabled: true, runnable: true,
  schedule_text: 'every day at 9', action: {type: 'remind'}};
const pulse = {state: 'fresh', observed_at: '2026-12-09T08:01:00Z', last_at: '2026-12-09T08:00:45Z',
  age_s: 15, pid: 1234, interval_s: 15, stale_s: 45};
const recovery = {scan: 'complete', checked_at: '2026-12-09T08:00:30Z', failures: 0, more: false,
  recent: [
    {job_id: 'job-42', slot: '2026-12-09T08:00:00Z', action: 'queued', reason: null, status: 'queued', request_id: 'req-1'},
    {job_id: 'job-42', slot: '2026-12-08T08:00:00Z', action: 'merged', reason: null, status: 'completed', request_id: 'req-0', run_id: 33, run_status: 'failed'},
    {job_id: 'missing-job', slot: '2026-12-07T08:00:00Z', action: 'missed', reason: 'outside_window', status: null, request_id: null},
  ]};

function fetchJobs(listings: any[]) {
  let index = 0;
  const calls: string[] = [];
  global.fetch = vi.fn(async (url: any) => {
    const path = String(url);
    calls.push(path);
    const value = path.endsWith('/api/jobs') ? listings[Math.min(index++, listings.length - 1)] : {};
    if (value instanceof Error) throw value;
    return {ok: true, status: 200, json: async () => value} as Response;
  }) as any;
  return calls;
}

afterEach(() => { document.documentElement.lang = ''; vi.restoreAllMocks(); });

it('distinguishes an earlier enqueue from a pruned request with no known outcome', async () => {
  const recent = [{...recovery.recent[0], status: null}];
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery: {...recovery, recent}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).toContain('req-1');
  expect(region.textContent).toContain('request status unavailable');
});

it('shows timestamped pulse and traceable recovery outcomes without claiming a merged request ran', async () => {
  const calls = fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).toContain('At snapshot: fresh');
  expect(region.textContent).toContain(showStamp('2026-12-09T08:01:00Z'));
  expect(region.textContent).toContain(showStamp('2026-12-09T08:00:45Z'));
  expect(region.textContent).toContain('Recovery scan complete');
  expect(region.textContent).toContain('Daily summary');
  expect(region.textContent).toContain('job-42');
  expect(region.textContent).toContain('req-1');
  expect(region.textContent).toContain('queued');
  expect(region.textContent).toContain('merged with existing request. The merge alone does not prove a run or delivery');
  expect(region.textContent).toContain('request status completed');
  expect(region.textContent).toContain('run #33 · run outcome failed');
  expect(region.textContent).toContain('run outcome do not prove delivery');
  expect(region.textContent).toContain('missed: outside recovery window');
  expect(region.querySelector('time[data-snapshot]')?.getAttribute('datetime')).toBe(pulse.observed_at);
  expect(screen.queryByText('LIVE')).toBeNull();
  expect(screen.queryByRole('button', {name: /tick due jobs/i})).toBeNull();
  fireEvent.click(within(region).getByRole('button', {name: 'Refresh scheduler status'}));
  await waitFor(() => expect(calls.filter(path => path.endsWith('/api/jobs')).length).toBe(2));
});

const owner = {state: 'this_process', process: 'verified', pid: 1234, process_started_at: '2026-12-09T07:00:00+00:00',
  claimed_at: '2026-12-09T07:00:05+00:00', beat_at: '2026-12-09T08:00:45+00:00', recorded: true};

it.each([
  ['this hub', owner, `Scheduler owner: this hub · PID 1234, started ${showStamp('2026-12-09T07:00:00+00:00')} · verified by process start`, false],
  ['another live process', {...owner, state: 'other_process', pid: 77},
    'another process. Stop it if you did not start it · PID 77', true],
  ['the runtime coordinator', {...owner, state: 'other_process', role: 'coordinator', expected: true, pid: 77},
    'the runtime coordinator, which runs beside the hub · PID 77', false],
  ['a coordinator without a heartbeat', {...owner, state: 'other_process', role: 'coordinator', expected: false, pid: 77},
    'has stopped sending its heartbeat. Restart its service: jarvis-runtime, or runtime-coordinator in Docker · PID 77', true],
  ['an ended owner', {...owner, state: 'unowned', process: 'gone', pid: 77}, 'none · last owner PID 77', true],
  ['a reused PID', {...owner, state: 'unowned', process: 'reused'}, 'that PID now belongs to another process', true],
  ['an unprovable identity', {...owner, state: 'other_process', process: 'unverified'}, 'identity not verified', true],
  ['an unusable lock', {...owner, state: 'unverified', process: null, pid: null, recorded: false},
    'Scheduler owner: not verified · owner record unavailable', true],
])('names %s as the scheduler owner', async (_name, value, text, warns) => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery, owner: value}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).toContain(text);
  const line = within(region).getByText(/Scheduler owner/);
  expect(line.getAttribute('style')?.includes('--amber') ?? false).toBe(warns);
});

it('warns in Romanian about another process that owns the scheduler', async () => {
  document.documentElement.lang = 'ro';
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery, owner: {...owner, state: 'other_process', pid: 77}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Diagnosticarea planificatorului'});
  expect(region.textContent).toContain('Procesul planificatorului: alt proces. Oprește-l dacă nu l-ai pornit tu');
  expect(region.textContent).toContain(`PID 77, pornit ${showStamp('2026-12-09T07:00:00+00:00')} · verificat prin pornirea procesului`);
});

it('says nothing about an owner when an older hub does not report one', async () => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).not.toContain('Scheduler owner');
});

it('keeps three newest outcomes visible and collapses older records', async () => {
  const older = [1, 2, 3, 4].map(day => ({job_id: 'job-42', slot: `2026-12-0${day}T08:00:00Z`, action: 'queued', reason: null,
    status: 'queued', request_id: `req-${day}`}));
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery: {...recovery, recent: older}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(within(region).getByText('1 older outcomes')).toBeTruthy();
  expect(within(region).getByText('req-4', {selector: 'code'})).toBeTruthy();
  expect(within(region).getByText('req-1', {selector: 'code'}).closest('details')?.open).toBe(false);
});

it('marks a linked run with missing history as an unavailable outcome', async () => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery: {...recovery, recent: [
    {...recovery.recent[0], status: 'completed', run_id: 44, run_status: null},
  ]}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).toContain('run #44 · run outcome unavailable (history missing)');
});

it.each(['paused', 'stale', 'waiting', 'stopped', 'unavailable'])('labels %s as a snapshot and offers no tick', async state => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse: {...pulse, state}, recovery: {...recovery, recent: []}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(region.textContent).toContain(`At snapshot: ${state}`);
  expect(screen.queryByRole('button', {name: /tick due jobs/i})).toBeNull();
});

it('offers manual tick only for a confirmed stopped scheduler', async () => {
  fetchJobs([{jobs: [job], scheduler: {alive: false, pulse: {...pulse, state: 'stopped'}, recovery}}]);
  render(<JobsPanel />);
  await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(screen.getByRole('button', {name: /tick due jobs/i})).toBeTruthy();
});

it.each(['paused', 'stale', 'unavailable'])('does not offer manual tick for %s despite alive=false', async state => {
  fetchJobs([{jobs: [job], scheduler: {alive: false, pulse: {...pulse, state}, recovery}}]);
  render(<JobsPanel />);
  await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(screen.queryByRole('button', {name: /tick due jobs/i})).toBeNull();
});

it('keeps a failed refresh visibly uncertain even while cached pulse and rows remain', async () => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, recovery}}, new Error('offline')]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  fireEvent.click(within(region).getByRole('button', {name: 'Refresh scheduler status'}));
  await waitFor(() => expect(region.textContent).toContain('Refresh failed. Showing cached snapshot only'));
  expect(region.textContent).toContain('At snapshot: fresh');
  expect(screen.getByText('Daily summary')).toBeTruthy();
});

it.each(['paused', 'stale', 'unavailable'])('hides the next scheduled time when pulse is %s', async state => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse: {...pulse, state}, recovery, timezone: 'UTC',
    next_runs: {'job-42': '2026-12-10T09:00:00Z'}}}]);
  render(<JobsPanel />);
  await screen.findByRole('region', {name: 'Scheduler diagnostics'});
  expect(screen.queryByText(/Next scheduled/)).toBeNull();
});

it('renders Romanian status, recovery and refresh labels', async () => {
  document.documentElement.lang = 'ro';
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse: {...pulse, state: 'paused'}, recovery: {...recovery, scan: 'incomplete', failures: 2}}}]);
  render(<JobsPanel />);
  const region = await screen.findByRole('region', {name: 'Diagnosticarea planificatorului'});
  expect(region.textContent).toContain('La citire: în pauză');
  expect(region.textContent).toContain('Verificare recuperare incompletă');
  expect(region.textContent).toContain('2 erori');
  expect(within(region).getByRole('button', {name: 'Actualizează starea planificatorului'})).toBeTruthy();
});

it('preserves the older scheduler warning when the pulse fields are absent', async () => {
  fetchJobs([{jobs: [job], scheduler: {alive: false}}]);
  render(<JobsPanel />);
  await screen.findByText('Daily summary');
  expect(screen.getByText(/scheduler not running/)).toBeTruthy();
  expect(screen.queryByRole('region', {name: 'Scheduler diagnostics'})).toBeNull();
});

it.each([
  [{trigger: 'off', at: null, problem: ''}, 'When the hub is not running: its jobs wait until you start it. Set jobs.wake in Settings to have it started', false],
  [{trigger: 'computer', at: '2026-12-28T06:58:30+00:00', problem: ''},
    `When the hub is not running: this computer’s own timer starts it for the next job · ${showStamp('2026-12-28T06:58:30+00:00')}`, false],
  [{trigger: 'file', at: null, problem: ''}, 'When the hub is not running: another scheduler starts it, from jobs/wake.json · no job is due', false],
  [{trigger: 'computer', at: null, problem: 'this computer has no systemd'},
    'When the hub is not running: nothing starts it for its next job. this computer has no systemd', true],
])('says what starts the hub while it is not running: %o', async (wake, text, warns) => {
  fetchJobs([{jobs: [job], scheduler: {alive: true, pulse, wake, recovery: {...recovery, recent: []}}}]);
  render(<JobsPanel />);
  const line = await screen.findByText(/When the hub is not running/);
  expect(line.textContent).toBe(text);
  expect(line.getAttribute('style') || '').toMatch(warns ? /amber/ : /^(?!.*amber)/);
});
