import React from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { JobsPanel } from '../panels/jobs';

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
  expect(region.textContent).toContain('2026-12-09T08:01:00Z');
  expect(region.textContent).toContain('2026-12-09T08:00:45Z');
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
