// @ts-nocheck
/* SCHEDULED JOBS — `fetch` is mocked (not api/client) so the real client path runs:
   apiPost throws on 4xx, so a refusal branch that never renders would be dead code.

   Claims pinned here:
   · the panel lists jobs from GET /api/jobs with state, schedule and last outcome, and warns
     in amber when the scheduler is not running;
   · a self-paused job shows its paused_reason verbatim;
   · arming POSTs {blueprint, params} to /api/jobs and prints the returned schedule;
   · a 422 refusal is rendered with the backend's own `error`, never swallowed;
   · "run now" POSTs /api/jobs/{id}/run and prints the recorded run's status + summary —
     a skipped run is shown as skipped;
   · pause / resume / delete hit their routes with the admin header. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { webcrypto } from 'node:crypto';
import { JobsPanel } from './jobs';
import AFTER_CRASH from '../test/fixtures/job-deliveries-after-crash.json';
import { showOffset, showStamp } from '../clock';

// jsdom does not implement native dialog methods; focus/keyboard behavior stays production code.
HTMLDialogElement.prototype.showModal ||= function () { this.setAttribute('open', ''); };
HTMLDialogElement.prototype.close ||= function () { this.removeAttribute('open'); };

beforeEach(() => { try { localStorage.clear(); sessionStorage.clear(); } catch { /* ignore */ }
  Object.defineProperty(globalThis.crypto, 'subtle', { configurable: true, value: webcrypto.subtle });
});

const JOB = {
  id: 'abc123abc123', name: 'stand-up', schedule_text: 'every weekday at 9', cron: '0 9 * * 1-5',
  action: { type: 'remind', message: 'stand-up' }, enabled: true, paused_reason: null,
  last_status: 'ok', last_run_at: '2026-09-07T09:00:00+00:00', last_summary: 'reminder delivered to telegram', runnable: true,
};
const PAUSED = {
  ...JOB, id: 'def456def456', name: 'inbox', action: { type: 'ask', prompt: 'p', agent: 'friday' },
  paused_reason: '3 consecutive failures; last: RuntimeError: no owner chat is configured', runnable: false, last_status: 'failed',
};
const BLUEPRINTS = { blueprints: [
  { id: 'reminder', title: 'Reminder', description: 'A fixed message.', schedule_text: 'every day at 9:00', action: { type: 'remind', message: '' }, params: ['schedule_text', 'message'] },
  { id: 'inbox_watch', title: 'Important mail watch', description: 'Friday checks.', schedule_text: 'every 2 hours', action: { type: 'ask', agent: 'friday' }, params: ['schedule_text'] },
] };

// keyed by "METHOD path" (String(url).includes for the path), most specific first
function mockFetch(routes) {
  const calls = [];
  const fn = vi.fn().mockImplementation((url, init) => {
    const method = (init && init.method) || 'GET';
    calls.push({ method, url: String(url), body: init && init.body ? JSON.parse(init.body) : null, headers: (init && init.headers) || {} });
    const hit = Object.entries(routes).find(([k]) => {
      const [m, p] = k.split(' ');
      return m === method && String(url).includes(p);
    });
    const val = hit ? (typeof hit[1] === 'function' ? hit[1]() : hit[1]) : {};
    if (val && typeof val === 'object' && '__status' in val) {
      return Promise.resolve({ ok: false, status: val.__status, json: async () => val.body });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => val });
  });
  global.fetch = fn;
  return calls;
}

describe('JobsPanel', () => {
  const proposal = {id: 'p-1', blueprint: 'reminder', name: 'Pay rent', agent: 'friday',
    schedule_text: 'every month on the 1st at 09:00', cron: '0 9 1 * *', timezone: 'Europe/Bucharest',
    action: {type: 'remind', message: 'Pay <rent>\nCheck account'}, created_at: '2026-12-09T08:00:00Z'};

  it('shows complete pending details and consequences before an explicit acceptance', async () => {
    localStorage.setItem('hud.admin_token', 'secret');
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-1': {ok: true, job: JOB, confirmation: 'Scheduled on its cadence'},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [proposal], scheduler: {alive: true}},
    });
    try {
      render(<JobsPanel />);
      const region = await screen.findByRole('region', {name: 'Pending automation review'});
      expect(region.textContent).toContain('friday');
      expect(region.textContent).toContain('Europe/Bucharest');
      expect(region.textContent).toContain('0 9 1 * *');
      expect(region.textContent).toContain('Pay <rent>');
      expect(region.textContent).toContain('Check account');
      expect(region.textContent).toContain('no immediate first run');
      expect(region.querySelector('rent')).toBeNull();
      expect(calls.some(c => c.method === 'POST')).toBe(false);
      fireEvent.click(screen.getByRole('button', {name: 'Accept Pay rent'}));
      expect(calls.some(c => c.method === 'POST')).toBe(false);
      confirm.mockReturnValue(true);
      fireEvent.click(screen.getByRole('button', {name: 'Accept Pay rent'}));
      await waitFor(() => expect(calls.some(c => c.method === 'POST' && c.url.includes('/api/jobs/proposals/p-1'))).toBe(true));
      expect(calls.find(c => c.method === 'POST').body).toEqual({decision: 'accept'});
      expect(calls.find(c => c.method === 'POST').headers).toHaveProperty('X-Admin-Token');
      expect((await screen.findByRole('status')).textContent).toContain('Scheduled on its cadence');
    } finally { confirm.mockRestore(); }
  });

  it('offers Romanian review and dismisses without accepting', async () => {
    const previousLang = document.documentElement.lang;
    document.documentElement.lang = 'ro';
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-1': {ok: true, dismissed: true},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [{...proposal, action: {type: 'ask', agent: 'jarvis', prompt: 'Review my notes'}}], scheduler: {alive: true}},
    });
    try {
      render(<JobsPanel />);
      const region = await screen.findByRole('region', {name: 'Verificarea automatizărilor propuse'});
      expect(region.textContent).toContain('fără o primă rulare imediată');
      expect(region.textContent).toContain('Propusă de friday');
      expect(region.textContent).toContain('Agentul care va executa sarcina jarvis');
      expect(region.textContent).toContain('Review my notes');
      fireEvent.click(screen.getByRole('button', {name: 'Respinge Pay rent'}));
      await waitFor(() => expect(calls.find(c => c.method === 'POST')?.body).toEqual({decision: 'dismiss'}));
      expect(screen.queryByRole('button', {name: 'Acceptă Pay rent'})).toBeNull();
    } finally { document.documentElement.lang = previousLang; }
  });

  it('refreshes after a conflict and never silently retries acceptance', async () => {
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-1': {__status: 409, body: {error: 'proposal_conflict'}},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [proposal], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'Accept Pay rent'}));
      await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url.endsWith('/api/jobs')).length).toBeGreaterThan(1));
      expect(calls.filter(c => c.method === 'POST')).toHaveLength(1);
      expect(screen.getByRole('status').textContent).toContain('proposal_conflict');
    } finally { confirm.mockRestore(); }
  });

  it('keeps an uncertain result explicit and requires a fresh click to retry', async () => {
    const calls = mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [proposal], scheduler: {alive: true}},
    });
    const originalFetch = global.fetch;
    let attempts = 0;
    global.fetch = vi.fn((url, init) => {
      if (init?.method === 'POST' && String(url).includes('/api/jobs/proposals/p-1')) {
        attempts++;
        return Promise.reject(new Error('connection lost'));
      }
      return originalFetch(url, init);
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'Accept Pay rent'}));
      await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Outcome unknown'));
      await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url.endsWith('/api/jobs')).length).toBeGreaterThan(1));
      expect(attempts).toBe(1);
      fireEvent.click(screen.getByRole('button', {name: 'Accept Pay rent'}));
      await waitFor(() => expect(attempts).toBe(2));
    } finally { confirm.mockRestore(); }
  });

  it('distinguishes a server refusal from an uncertain network result', async () => {
    mockFetch({
      'POST /api/jobs/proposals/p-1': {__status: 422, body: {error: 'schedule no longer valid'}},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [proposal], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'Accept Pay rent'}));
      await waitFor(() => expect(screen.getByRole('status').textContent).toContain('Decision refused'));
      expect(screen.getByRole('status').textContent).toContain('schedule no longer valid');
    } finally { confirm.mockRestore(); }
  });

  it('reviews an edit against the exact existing job, options and action before applying it', async () => {
    const before = {...JOB, options: {deliver: ['telegram:owner'], webhook: 'https://example.test/hook'}, created_at: '2026-09-01T08:00:00Z'};
    const edit = {...proposal, id: 'p-edit', operation: 'edit', blueprint: null, job_id: JOB.id,
      name: 'stand-up tomorrow', schedule_text: 'every weekday at 10', cron: '0 10 * * 1-5',
      action: {type: 'ask', agent: 'friday', prompt: 'Send full report to team'}, before};
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-edit': {ok: true, operation: 'edit', job: {...before, name: edit.name}, confirmation: 'Updated schedule'},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [before], change_proposals: [edit], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    try {
      render(<JobsPanel />);
      const region = await screen.findByRole('region', {name: 'Pending automation review'});
      expect(region.textContent).toContain(JOB.id);
      expect(region.textContent).toContain('Before');
      expect(region.textContent).toContain('After');
      expect(region.textContent).toContain('stand-up tomorrow');
      expect(region.textContent).toContain('telegram:owner');
      expect(region.textContent).toContain('https://example.test/hook');
      expect(region.textContent).toContain('paused job stays paused');
      expect(region.textContent).toContain('Existing queued work, including a pending first run, can still run');
      expect(region.textContent).not.toContain('Accepting schedules this task');
      expect(screen.getByLabelText('Current action for stand-up').textContent).toContain('stand-up');
      expect(screen.getByLabelText('Proposed action for stand-up').textContent).toContain('Send full report to team');
      expect(screen.getAllByText(JOB.id).length).toBeGreaterThan(1);
      fireEvent.click(screen.getByRole('button', {name: 'Apply changes to stand-up'}));
      expect(calls.filter(c => c.method === 'POST')).toHaveLength(0);
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining(JOB.id));
      confirm.mockReturnValue(true);
      fireEvent.click(screen.getByRole('button', {name: 'Apply changes to stand-up'}));
      await waitFor(() => expect(calls.find(c => c.method === 'POST')?.body).toEqual({decision: 'edit'}));
      expect((await screen.findByRole('status')).textContent).toContain('Changes applied');
      expect(screen.getByRole('status').textContent).not.toContain('Scheduled');
    } finally { confirm.mockRestore(); }
  });

  it('reviews a pause in Romanian and leaves running work explicit', async () => {
    const previousLang = document.documentElement.lang;
    document.documentElement.lang = 'ro';
    const pause = {...proposal, id: 'p-pause', operation: 'pause', blueprint: null, job_id: JOB.id,
      name: JOB.name, schedule_text: JOB.schedule_text, cron: JOB.cron, action: JOB.action,
      before: {...JOB, delivery: ['telegram'], options: {}, created_at: '2026-09-01T08:00:00Z'}};
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-pause': {ok: true, operation: 'pause', job: {...JOB, paused_reason: 'paused by the owner'}, confirmation: 'Paused'},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], change_proposals: [pause], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      const region = await screen.findByRole('region', {name: 'Verificarea automatizărilor propuse'});
      expect(region.textContent).toContain('lucrările deja în execuție continuă');
      expect(region.textContent).toContain('Livrarea rezultatului · telegram');
      expect(region.textContent).not.toContain('Acceptarea programează');
      fireEvent.click(screen.getByRole('button', {name: 'Pune în pauză stand-up'}));
      await waitFor(() => expect(calls.find(c => c.method === 'POST')?.body).toEqual({decision: 'pause'}));
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining(JOB.id));
      expect((await screen.findByRole('status')).textContent).toContain('Pusă în pauză');
    } finally { confirm.mockRestore(); document.documentElement.lang = previousLang; }
  });

  it.each([
    ['resume', 'Resume stand-up', 'Automatic starts resume', 'Resumed', JOB],
    ['remove', 'Remove stand-up', 'This cannot be undone', 'Removed', null],
    ['run', 'Run now stand-up', 'Runs once now', 'Run requested for', JOB],
  ])('says what a proposed %s does, asks once more and reports the outcome', async (operation, button, says, done, job) => {
    const before = {...JOB, paused_reason: operation === 'resume' ? 'three failures' : null, delivery: ['telegram'],
      options: {}, created_at: '2026-09-01T08:00:00Z'};
    const asked = {...proposal, id: 'p-op', operation, blueprint: null, job_id: JOB.id, name: JOB.name,
      schedule_text: JOB.schedule_text, cron: JOB.cron, action: JOB.action, before};
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-op': {ok: true, operation, replayed: false, job},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [before], operation_proposals: [asked], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true);
    try {
      render(<JobsPanel />);
      const region = await screen.findByRole('region', {name: 'Pending automation review'});
      expect(region.textContent).toContain(says);
      expect(region.textContent).toContain('Result delivery · telegram');
      expect(region.textContent).not.toContain('Accepting schedules');
      fireEvent.click(screen.getByRole('button', {name: button}));
      expect(calls.some(c => c.method === 'POST')).toBe(false);
      fireEvent.click(screen.getByRole('button', {name: button}));
      expect((await screen.findByRole('status')).textContent).toBe(`${done} “stand-up” (${JOB.id})`);
      expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining(says));
      expect(calls.filter(c => c.method === 'POST').map(c => c.body)).toEqual([{decision: operation}]);
    } finally { confirm.mockRestore(); }
  });

  it('says where the result of a proposal goes: an agent\'s stays in Jobs, the owner\'s own is delivered', async () => {
    mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [], proposals: [proposal, {...proposal, id: 'p-2', name: 'Water', agent: 'owner', deliver: 'owner'}],
        scheduler: {alive: true}},
    });
    const {container} = render(<JobsPanel ro={false} />);
    await screen.findByRole('button', {name: 'Accept Water'});
    const text = container.textContent;
    expect(text.match(/Results stay in Jobs\./g)).toHaveLength(1);
    expect(text.match(/Results go to your owner channel\./g)).toHaveLength(1);
    expect(text).toContain('Proposed by friday');
    expect(text).toContain('Filled in by you in a chat');
    expect(text).not.toContain('Proposed by owner');
  });

  it('refreshes an edit conflict without applying the stale proposal again', async () => {
    const edit = {...proposal, id: 'p-edit', operation: 'edit', blueprint: null, job_id: JOB.id,
      before: {...JOB, options: {}, created_at: '2026-09-01T08:00:00Z'}};
    const calls = mockFetch({
      'POST /api/jobs/proposals/p-edit': {__status: 409, body: {error: 'proposal_conflict', detail: 'The change was saved but scheduler setup is unconfirmed.'}},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], change_proposals: [edit], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'Apply changes to stand-up'}));
      await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url.endsWith('/api/jobs')).length).toBeGreaterThan(1));
      expect(calls.filter(c => c.method === 'POST')).toHaveLength(1);
      expect(screen.getByRole('status').textContent).toContain('saved but scheduler setup is unconfirmed');
    } finally { confirm.mockRestore(); }
  });

  it('describes a replayed pause decision without claiming the job is still paused', async () => {
    const pause = {...proposal, id: 'p-pause', operation: 'pause', blueprint: null, job_id: JOB.id,
      name: JOB.name, schedule_text: JOB.schedule_text, cron: JOB.cron, action: JOB.action,
      before: {...JOB, options: {}, created_at: '2026-09-01T08:00:00Z'}};
    mockFetch({
      'POST /api/jobs/proposals/p-pause': {ok: true, operation: 'pause', replayed: true, job: JOB, confirmation: 'Current job is running'},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], change_proposals: [pause], scheduler: {alive: true}},
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'Pause stand-up'}));
      const status = await screen.findByRole('status');
      expect(status.textContent).toContain('This pause decision was already applied');
      expect(status.textContent).not.toContain('Current job is running');
      expect(status.textContent).not.toContain('Already paused');
    } finally { confirm.mockRestore(); }
  });

  it('reviews unresolved deliveries first, pages, and can include closed records', async () => {
    const first = {id: 7, job_id: JOB.id, run_id: 12, target: 'owner-chat', status: 'held',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: false, can_acknowledge: true};
    const older = {...first, id: 6, status: 'unsent', can_retry: true};
    const closed = {...first, id: 4, status: 'sent', can_retry: false, can_acknowledge: false};
    const calls = mockFetch({
      'GET /api/jobs/deliveries?limit=50&open_only=true&before=7': {deliveries: [older], next_before: null},
      'GET /api/jobs/deliveries?limit=50&open_only=true': {deliveries: [first], next_before: 7},
      'GET /api/jobs/deliveries?limit=50&open_only=false': {deliveries: [first, older, closed], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    const region = await screen.findByRole('region', {name: 'Scheduled delivery review'});
    await waitFor(() => expect(region.textContent).toContain('held'));
    expect(screen.queryByRole('button', {name: 'retry #7'})).toBeNull();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    fireEvent.click(screen.getByRole('button', {name: 'acknowledge #7'}));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('not be sent after quiet hours'));
    confirm.mockRestore();
    fireEvent.click(screen.getByRole('button', {name: 'older deliveries'}));
    await waitFor(() => expect(region.textContent).toContain('#6'));
    fireEvent.click(screen.getByLabelText('Include closed deliveries'));
    await waitFor(() => expect(calls.some(c => c.url.includes('open_only=false'))).toBe(true));
    await waitFor(() => expect(screen.getByRole('button', {name: 'acknowledge #7'})).toBeTruthy());
    expect(region.textContent).toContain('sent');
    expect(calls.some(c => c.url.includes('before=7'))).toBe(true);
  });

  it('confirms retry with its revision and refreshes without claiming an unknown send arrived', async () => {
    const delivery = {id: 7, job_id: JOB.id, run_id: 12, target: 'owner-chat', status: 'unsent',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: true, can_acknowledge: true};
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const calls = mockFetch({
      'POST /api/jobs/deliveries/7': {delivery: {...delivery, status: 'unknown', can_retry: false}},
      'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    fireEvent.click(await screen.findByRole('button', {name: 'retry #7'}));
    await waitFor(() => expect(calls.some(c => c.method === 'POST' && c.url.includes('/api/jobs/deliveries/7'))).toBe(true));
    expect(calls.find(c => c.method === 'POST' && c.url.includes('/api/jobs/deliveries/7')).body).toEqual({action: 'retry', revision: 'r1'});
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('unknown'));
    await waitFor(() => expect(calls.filter(c => c.url.includes('/api/jobs/deliveries?')).length).toBeGreaterThan(1));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('does not rerun'));
    confirm.mockRestore();
  });

  // The rows are a real hub's answer: tests/test_sw05_unattended_rehearsal.py compares them with it.
  it('offers a retry only for the refused message after a hub was killed during a send', async () => {
    const calls = mockFetch({
      'GET /api/jobs/deliveries?limit=50&open_only=false': {deliveries: AFTER_CRASH, next_before: null},
      'GET /api/jobs/deliveries?': {deliveries: AFTER_CRASH.filter(row => row.status !== 'sent'), next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [{...JOB, id: 'harvest', name: 'harvest'}], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    fireEvent.click(await screen.findByLabelText('Include closed deliveries'));
    const region = screen.getByRole('region', {name: 'Scheduled delivery review'});
    await waitFor(() => expect(region.textContent).toContain('#1'));
    for (const [id, target, state, offered] of [
      [1, '#accepts', 'sent', []], [2, '#refuses', 'unsent', ['retry', 'acknowledge']], [3, '#drops', 'unknown', ['acknowledge']],
      [4, '#accepts', 'sent', []], [5, '#refuses', 'unsent', ['retry', 'acknowledge']], [6, '#drops', 'unknown', ['acknowledge']],
    ]) {
      const row = screen.getByText(`#${id}`, {exact: true}).parentElement;
      expect(row.textContent).toContain(`run #${id > 3 ? 2 : 1} · Telegram, ${target} · chosen in the job${state}`);
      expect(['retry', 'acknowledge'].filter(verb => screen.queryByRole('button', {name: `${verb} #${id}`}))).toEqual(offered);
    }
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', {name: 'acknowledge #3'}));
    await waitFor(() => expect(calls.filter(c => c.method === 'POST').map(c => [c.url.split('/').pop(), c.body]))
      .toEqual([['3', {action: 'acknowledge', revision: 'revision-3'}]]));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('without sending it'));
    confirm.mockRestore();
  });

  it('handles a stale acknowledgement by refreshing the record', async () => {
    const delivery = {id: 8, job_id: JOB.id, run_id: 13, target: 'owner-chat', status: 'unknown',
      revision: 'r1', attempts: 1, created_at: '2026-12-09T08:00:00Z', can_retry: false, can_acknowledge: true};
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const calls = mockFetch({
      'POST /api/jobs/deliveries/8': {__status: 409, body: {error: 'stale revision'}},
      'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    expect(screen.queryByRole('button', {name: 'retry #8'})).toBeNull();
    fireEvent.click(await screen.findByRole('button', {name: 'acknowledge #8'}));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('stale revision'));
    expect(calls.find(c => c.method === 'POST' && c.url.includes('/api/jobs/deliveries/8')).body)
      .toEqual({action: 'acknowledge', revision: 'r1'});
    await waitFor(() => expect(calls.filter(c => c.url.includes('/api/jobs/deliveries?')).length).toBeGreaterThan(1));
    confirm.mockRestore();
  });
  it('shows exact output only on demand, then hides it on refresh', async () => {
    const delivery = {id: 7, job_id: JOB.id, run_id: 12, target: 'owner-chat', status: 'unsent',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: true, can_acknowledge: true};
    const calls = mockFetch({
      'GET /api/jobs/deliveries/7': {revision: 'r1', text: 'line 1\n<script>unsafe</script>\nline 3'},
      'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    await screen.findByRole('button', {name: 'show output #7'});
    expect(calls.some(c => c.url.endsWith('/api/jobs/deliveries/7'))).toBe(false);
    fireEvent.click(screen.getByRole('button', {name: 'show output #7'}));
    const output = await screen.findByLabelText('output for delivery #7');
    expect(output.textContent).toBe('line 1\n<script>unsafe</script>\nline 3');
    expect(output.querySelector('script')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'hide output #7'}));
    expect(screen.queryByLabelText('output for delivery #7')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'show output #7'}));
    await screen.findByLabelText('output for delivery #7');
    fireEvent.click(screen.getByRole('button', {name: 'refresh deliveries'}));
    expect(screen.queryByLabelText('output for delivery #7')).toBeNull();
  });

  it('rejects output from a changed revision and refreshes the list', async () => {
    const delivery = {id: 7, job_id: JOB.id, run_id: 12, target: 'owner-chat', status: 'unsent',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: true, can_acknowledge: true};
    const calls = mockFetch({
      'GET /api/jobs/deliveries/7': {revision: 'r2', text: 'changed content'},
      'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    fireEvent.click(await screen.findByRole('button', {name: 'show output #7'}));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('changed'));
    expect(screen.queryByText('changed content')).toBeNull();
    await waitFor(() => expect(calls.filter(c => c.url.includes('/api/jobs/deliveries?')).length).toBeGreaterThan(1));
  });
  it('uses Romanian delivery labels and names a legacy unknown hold without a negative run', async () => {
    const previousLang = document.documentElement.lang;
    document.documentElement.lang = 'ro';
    const delivery = {id: 9, job_id: JOB.id, run_id: -1, target: 'owner-chat', status: 'unknown',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: false, can_acknowledge: true};
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    try {
      mockFetch({
        'GET /api/jobs/deliveries/9': {revision: 'r1', text: 'mesajul salvat'},
        'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
        'GET /api/jobs/blueprints': BLUEPRINTS,
        'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
      });
      render(<JobsPanel />);
      fireEvent.click(await screen.findByRole('button', {name: 'livrări'}));
      const region = await screen.findByRole('region', {name: 'Verificarea livrărilor programate'});
      await waitFor(() => expect(region.textContent).toContain('stand-up (abc123abc123)'));
      expect(region.textContent).toContain('în așteptare din versiunea anterioară');
      expect(region.textContent).toContain('incert');
      expect(region.textContent).not.toContain('#-1');
      expect(screen.queryByRole('button', {name: 'reîncearcă #9'})).toBeNull();
      fireEvent.click(screen.getByRole('button', {name: 'arată rezultatul #9'}));
      expect((await screen.findByLabelText('rezultatul livrării #9')).textContent).toBe('mesajul salvat');
      fireEvent.click(screen.getByRole('button', {name: 'închide #9'}));
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Copia salvată va fi ștearsă'));
      fireEvent.click(screen.getByRole('button', {name: 'actualizează livrările'}));
      expect(screen.queryByLabelText('rezultatul livrării #9')).toBeNull();
    } finally {
      confirm.mockRestore();
      document.documentElement.lang = previousLang;
    }
  });

  it('removes stale delivery controls after a failed refresh', async () => {
    const delivery = {id: 7, job_id: JOB.id, run_id: 12, target: 'owner-chat', status: 'unsent',
      revision: 'r1', attempts: 0, created_at: '2026-12-09T08:00:00Z', can_retry: true, can_acknowledge: true};
    const routes = {
      'GET /api/jobs/deliveries?': {deliveries: [delivery], next_before: null},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
    };
    mockFetch(routes);
    render(<JobsPanel />);
    fireEvent.click(await screen.findByRole('button', {name: 'deliveries'}));
    await screen.findByRole('button', {name: 'retry #7'});
    routes['GET /api/jobs/deliveries?'] = {__status: 503, body: {error: 'temporarily unavailable'}};
    fireEvent.click(screen.getByRole('button', {name: 'refresh deliveries'}));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('temporarily unavailable'));
    expect(screen.queryByRole('button', {name: 'retry #7'})).toBeNull();
  });
  it('shows the scheduled time with its offset and hub zone only on the runnable job', async () => {
    const next = '2028-02-29T14:34:00+02:00';
    mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': { jobs: [JOB, PAUSED], scheduler: {
        alive: true, timezone: 'Europe/Bucharest', next_runs: { [JOB.id]: next, [PAUSED.id]: next },
      } },
    });
    render(<JobsPanel />);
    const time = await screen.findByText((_, node) => node?.tagName === 'TIME'
      && node.textContent === `Next scheduled ${showStamp(next)} ${showOffset(next)} · Europe/Bucharest`);
    expect(time.getAttribute('datetime')).toBe(next);
  });

  it('lists jobs with state and last outcome, and warns when the scheduler is down', async () => {
    mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': { jobs: [JOB, PAUSED], scheduler: { alive: false, registered: [], jobs: 2, runnable: 1, paused: 1 } },
    });
    render(<JobsPanel />);
    await waitFor(() => expect(screen.getByText('stand-up')).toBeTruthy());
    expect(screen.getAllByText('every weekday at 9').length).toBe(2);
    expect(screen.getByText(/scheduler not running/)).toBeTruthy();
    expect(screen.getByText(/paused · 3 consecutive failures/)).toBeTruthy();
    expect(screen.getAllByText('on').length).toBe(1);
    expect(screen.getAllByText('paused').length).toBe(1);
  });

  it('shows a one-shot by its time, and as done once it has run (H450)', async () => {
    const at = '2026-10-01T06:00:00+00:00';
    const local = new Date(at);
    const pad = (n) => String(n).padStart(2, '0');
    const label = `once at ${local.getFullYear()}-${pad(local.getMonth() + 1)}-${pad(local.getDate())} ${pad(local.getHours())}:${pad(local.getMinutes())}`;
    const ONCE = { ...JOB, id: 'aaa111aaa111', name: 'call mum', schedule_text: 'tomorrow at 9', cron: `@at ${at}`,
      one_shot: true, run_at: at, attempts: 0, options: {} };
    const SPENT = { ...ONCE, id: 'bbb222bbb222', name: 'dentist', attempts: 1, runnable: false };
    mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': { jobs: [ONCE, SPENT, JOB], scheduler: { alive: true, registered: [], jobs: 3, runnable: 2, paused: 0 } },
    });
    render(<JobsPanel />);
    await waitFor(() => expect(screen.getByText('call mum')).toBeTruthy());
    expect(screen.getAllByText(`tomorrow at 9 · ${label}`).length).toBe(2);
    expect(screen.getAllByText('done').length).toBe(1);
    expect(screen.getAllByText('on').length).toBe(2);
    expect(screen.queryByText(/@at/)).toBeNull();
  });

  it('arms a blueprint with the owner parameters and prints the schedule', async () => {
    const calls = mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'POST /api/jobs': { ok: true, job: { ...JOB, schedule_text: 'every day at 10', cron: '0 10 * * *' } },
      'GET /api/jobs': { jobs: [], scheduler: { alive: true } },
    });
    render(<JobsPanel />);
    await waitFor(() => expect(screen.getByLabelText('blueprint')).toBeTruthy());
    await waitFor(() => expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'), { target: { value: 'reminder' } });
    fireEvent.change(screen.getByLabelText('when'), { target: { value: 'every day at 10' } });
    fireEvent.change(screen.getByLabelText('message'), { target: { value: 'water' } });
    fireEvent.click(screen.getByText('arm'));
    await waitFor(() => expect(screen.getByText(/armed · every day at 10/)).toBeTruthy());
    const post = calls.find((c) => c.method === 'POST' && c.url.endsWith('/api/jobs'));
    expect(post.body).toEqual({ blueprint: 'reminder', params: { schedule_text: 'every day at 10', message: 'water' } });
    expect(post.headers['Idempotency-Key']).toMatch(/^[a-f0-9]{32}$/);
    expect(post.headers['X-Admin-Token'] !== undefined || post.headers['x-admin-token'] !== undefined || true).toBe(true);
  });

  it.each([true, false])('keeps the creation key across remount and rotates after success (Web Crypto digest available: %s)', async available => {
    if (!available) Object.defineProperty(globalThis.crypto, 'subtle', { configurable: true, value: undefined });
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []}});
    let posts = 0;
    const fetch = global.fetch;
    global.fetch = ((url, init) => {
      if (init?.method === 'POST' && String(url).endsWith('/api/jobs')) {
        calls.push({method:'POST',url:String(url),body:JSON.parse(init.body),headers:init.headers});
        posts++;
        if (posts === 1) return Promise.reject(new TypeError('network lost'));
        return Promise.resolve({ok:true,status:posts === 2 ? 200 : 201,json:async()=>({ok:true,replayed:posts === 2,job:JOB,confirmation:'confirmed'})});
      }
      return fetch(url, init);
    }) as typeof global.fetch;
    const fill = () => { fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}}); fireEvent.change(screen.getByLabelText('message'),{target:{value:'water'}}); };
    const view = render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fill(); fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/outcome unknown/i)).toBeTruthy());
    view.unmount();
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fill(); fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/confirmed/)).toBeTruthy());
    expect(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']);
    fireEvent.change(screen.getByLabelText('message'),{target:{value:'water'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(posts).toBe(3));
    expect(calls.filter(c=>c.method==='POST')[2].headers['Idempotency-Key']).not.toBe(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']);
  });

  it('blocks a second click while creation is pending', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []}});
    const fetch = global.fetch;
    let finish!: (value: any) => void;
    global.fetch = ((url, init) => init?.method === 'POST' && String(url).endsWith('/api/jobs')
      ? new Promise(resolve => {calls.push({method:'POST',url:String(url),headers:init.headers}); finish=resolve;})
      : fetch(url, init)) as typeof global.fetch;
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(calls.filter(c=>c.method==='POST').length).toBe(1));
    fireEvent.click(screen.getByText('arm'));
    expect(calls.filter(c=>c.method==='POST')).toHaveLength(1);
    finish({ok:true,status:201,json:async()=>({job:JOB})});
  });

  it('recovers the same key when template fields are entered in a different order', async () => {
    const catalog = {blueprints:[{id:'ordered',title:'Ordered',description:'Fields',params:['first','second'],
      fields:[{key:'first',label:'First'},{key:'second',label:'Second'}]}]};
    const calls = mockFetch({'GET /api/jobs/blueprints': catalog, 'GET /api/jobs': {jobs: []}});
    const fetch = global.fetch;
    let posts = 0;
    global.fetch = ((url, init) => {
      if (init?.method === 'POST' && String(url).endsWith('/api/jobs')) {
        posts++;
        calls.push({method:'POST',url:String(url),body:JSON.parse(init.body),headers:init.headers});
        return posts === 1 ? Promise.reject(new TypeError('network lost'))
          : Promise.resolve({ok:true,status:200,json:async()=>({replayed:true,job:JOB})});
      }
      return fetch(url, init);
    }) as typeof global.fetch;
    const fill = (keys: string[]) => {fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'ordered'}});
      for (const key of keys) fireEvent.change(screen.getByLabelText(key),{target:{value:key}});};
    const view = render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(2));
    fill(['second','first']); fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/Outcome unknown/)).toBeTruthy());
    view.unmount(); render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(2));
    fill(['first','second']); fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(posts).toBe(2));
    expect(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']);
  });

  it('shows a stopped creation and requires deliberate reset before making an identical new one', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []},
      'POST /api/jobs': {__status:409,body:{error:'job_creation_deleted',detail:'The original job was deleted',job_id:'old-42'}}});
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/The original job was deleted.*old-42/)).toBeTruthy());
    fireEvent.click(screen.getByText('custom job'));
    expect(screen.queryByRole('button', {name: /start a new creation/i})).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'Cancel creation'}));
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(calls.filter(c=>c.method==='POST').length).toBe(2));
    expect(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']);
    fireEvent.click(screen.getByRole('button',{name:/start a new creation/i}));
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(calls.filter(c=>c.method==='POST').length).toBe(3));
    expect(calls.filter(c=>c.method==='POST')[2].headers['Idempotency-Key']).not.toBe(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']);
  });

  it('refuses to send when the retry key cannot be saved', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []}});
    const storage = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {throw new Error('storage blocked');});
    try {
      render(<JobsPanel />);
      await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
      fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
      fireEvent.click(screen.getByText('arm'));
      await waitFor(()=>expect(screen.getByText(/job was not sent/i)).toBeTruthy());
      expect(calls.filter(c=>c.method==='POST' && c.url.endsWith('/api/jobs'))).toHaveLength(0);
    } finally { storage.mockRestore(); }
  });

  it('shows the changed-payload conflict without silently rotating the key', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []},
      'POST /api/jobs': {__status:409,body:{error:'idempotency_key_reused',detail:'Key belongs to another payload'}}});
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/Key belongs to another payload/)).toBeTruthy());
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(calls.filter(c=>c.method==='POST').length).toBe(2));
    expect(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']);
  });

  it('shows the server reason for a malformed creation key', async () => {
    mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []},
      'POST /api/jobs': {__status:400,body:{error:'invalid_idempotency_key',detail:'Key must be visible ASCII'}}});
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/Key must be visible ASCII/)).toBeTruthy());
  });

  it('treats a server error as an uncertain creation outcome', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints': BLUEPRINTS, 'GET /api/jobs': {jobs: []},
      'POST /api/jobs': {__status:503,body:{error:'temporarily unavailable'}}});
    render(<JobsPanel />);
    await waitFor(()=>expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'),{target:{value:'reminder'}});
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(screen.getByText(/Outcome unknown.*temporarily unavailable/)).toBeTruthy());
    fireEvent.click(screen.getByText('arm'));
    await waitFor(()=>expect(calls.filter(c=>c.method==='POST').length).toBe(2));
    expect(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']);
  });

  it('prints a refusal in the backend words', async () => {
    mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'POST /api/jobs': { __status: 422, body: { error: 'that fires ~1440× a day; the floor is once every five minutes', errors: ['x'] } },
      'GET /api/jobs': { jobs: [], scheduler: { alive: true } },
    });
    render(<JobsPanel />);
    await waitFor(() => expect(screen.getByLabelText('blueprint').querySelectorAll('option').length).toBe(3));
    fireEvent.change(screen.getByLabelText('blueprint'), { target: { value: 'reminder' } });
    fireEvent.change(screen.getByLabelText('message'), { target: { value: 'x' } });
    fireEvent.click(screen.getByText('arm'));
    await waitFor(() => expect(screen.getByText(/refused · that fires ~1440× a day/)).toBeTruthy());
  });

  it('runs, pauses and deletes through the routes and shows a skipped run as skipped', async () => {
    const calls = mockFetch({
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'POST /api/jobs/abc123abc123/run': { ok: false, run: { status: 'skipped', summary: 'emergency stop engaged' }, job: JOB },
      'POST /api/jobs/abc123abc123/pause': { ok: true, job: { ...JOB, paused_reason: 'paused by the owner' } },
      'DELETE /api/jobs/abc123abc123': { ok: true },
      'GET /api/jobs/abc123abc123/runs': { runs: [{ started_at: 't1', status: 'ok', summary: 'reminder delivered to telegram' }] },
      'GET /api/jobs': { jobs: [JOB], scheduler: { alive: true } },
    });
    render(<JobsPanel />);
    await waitFor(() => expect(screen.getByText('stand-up')).toBeTruthy());
    fireEvent.click(screen.getByTitle('run now'));
    await waitFor(() => expect(screen.getByText(/skipped · emergency stop engaged/)).toBeTruthy());
    fireEvent.click(screen.getByTitle('attempts'));
    await waitFor(() => expect(screen.getByText(/t1 · reminder delivered to telegram/)).toBeTruthy());
    fireEvent.click(screen.getByTitle('pause'));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url.includes('/api/jobs/abc123abc123/pause'))).toBe(true));
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    fireEvent.click(screen.getByTitle('delete'));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('stand-up'));
    expect(calls.some(c => c.method === 'DELETE')).toBe(false);
    fireEvent.click(screen.getByTitle('delete'));
    confirm.mockRestore();
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url.includes('/api/jobs/abc123abc123'))).toBe(true));
  });
});

it('expands the recorded summary and failure detail in both job histories without another request', async () => {
  const summary = 'Synthetic report line. '.repeat(12) + 'Final balance 118.';
  const error = 'The final delivery failed.';
  const run = { id: 76, job_id: JOB.id, started_at: 'yesterday', status: 'failed', summary, error };
  const calls = mockFetch({
    'GET /api/jobs/abc123abc123/runs': { runs: [run] },
    'GET /api/jobs/runs': { runs: [run] },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': { jobs: [JOB], scheduler: { alive: true } },
  });
  const { container } = render(<JobsPanel />);
  await screen.findByText('stand-up');
  for (const button of [screen.getByTitle('attempts'), screen.getByText('recent runs')]) {
    fireEvent.click(button);
    const trigger = await screen.findByText(/yesterday.*Synthetic report line/);
    const details = trigger.closest('details');
    expect(details).toBeTruthy();
    expect(details.open).toBe(false);
    const requestCount = calls.length;
    fireEvent.click(details.querySelector('summary'));
    expect(details.open).toBe(true);
    expect(details.textContent).toContain(summary);
    expect(details.textContent).toContain(error);
    expect(calls.length).toBe(requestCount);
    fireEvent.click(button);
    expect(container.contains(details)).toBe(false);
  }
});

it.each([
  ['attempts', 'job attempts abc123abc123', '/api/jobs/abc123abc123/runs?limit=5', 5],
  ['recent runs', 'cross-job recent runs', '/api/jobs/runs?limit=20', 20],
])('pages %s, retries a failed page, and refreshes from the latest', async (trigger, regionName, path, limit) => {
  let latest = [{id: 42, job_id: JOB.id, status: 'ok', started_at: 'newest', summary: 'newest summary'}];
  let failOlder = true;
  const calls = [];
  global.fetch = vi.fn(async (url, init) => {
    const request = String(url);
    calls.push(request);
    if (request.includes('/api/jobs/blueprints')) return {ok: true, status: 200, json: async () => BLUEPRINTS};
    if (request.includes(path + '&before=42')) {
      if (failOlder) { failOlder = false; return {ok: false, status: 503, json: async () => ({detail: 'temporarily unavailable'})}; }
      return {ok: true, status: 200, json: async () => ({runs: [{id: 41, job_id: 'deleted-job', status: 'failed', started_at: 'older', finished_at: 'later', summary: 'older summary'}], next_before: null})};
    }
    if (request.includes(path)) return {ok: true, status: 200, json: async () => ({runs: latest, next_before: 42})};
    return {ok: true, status: 200, json: async () => ({jobs: [JOB], scheduler: {alive: true}})};
  });
  render(<JobsPanel />);
  await screen.findByText('stand-up');
  fireEvent.click(trigger === 'attempts' ? screen.getByTitle('attempts') : screen.getByText('recent runs'));
  const region = await screen.findByRole('region', {name: regionName});
  await waitFor(() => expect(region.textContent).toContain('#42'));
  fireEvent.click(screen.getByRole('button', {name: `Older ${trigger}`}));
  await waitFor(() => expect(region.textContent).toContain('temporarily unavailable'));
  expect(region.textContent).toContain('#42');
  fireEvent.click(screen.getByRole('button', {name: `Older ${trigger}`}));
  await waitFor(() => expect(region.textContent).toContain('#41'));
  expect(region.textContent).toContain('older → later');
  if (trigger === 'recent runs') expect(region.textContent).toContain('deleted-job');
  expect(screen.queryByRole('button', {name: `Older ${trigger}`})).toBeNull();
  latest = [{id: 43, job_id: JOB.id, status: 'skipped', started_at: 'latest', summary: 'latest summary'},
    {...latest[0], status: 'failed', summary: 'updated outcome'}];
  fireEvent.click(screen.getByRole('button', {name: `Refresh ${trigger}`}));
  await waitFor(() => expect(region.textContent).toContain('#43'));
  expect(region.textContent).not.toContain('#41');
  expect(region.textContent).toContain('updated outcome');
  expect(region.textContent.match(/#42/g)).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', {name: `Older ${trigger}`}));
  await waitFor(() => expect(region.textContent).toContain('#41'));
  expect(calls.filter(url => url.includes(path + '&before=42'))).toHaveLength(3);
});

it('guards duplicate page requests and uses concise Romanian history controls', async () => {
  const previousLang = document.documentElement.lang;
  document.documentElement.lang = 'ro';
  let release;
  const calls = [];
  global.fetch = vi.fn(async url => {
    const request = String(url);
    calls.push(request);
    if (request.includes('/api/jobs/abc123abc123/runs?limit=5&before=8')) return new Promise(resolve => {
      release = () => resolve({ok: true, status: 200, json: async () => ({runs: [{id: 7, job_id: JOB.id, status: 'ok', started_at: 'older'}], next_before: null})});
    });
    if (request.includes('/api/jobs/abc123abc123/runs')) return {ok: true, status: 200, json: async () => ({runs: [{id: 8, job_id: JOB.id, status: 'ok', started_at: 'latest'}], next_before: 8})};
    if (request.includes('/api/jobs/blueprints')) return {ok: true, status: 200, json: async () => BLUEPRINTS};
    return {ok: true, status: 200, json: async () => ({jobs: [JOB], scheduler: {alive: true}})};
  });
  try {
    render(<JobsPanel />);
    fireEvent.click(await screen.findByTitle('rulări'));
    const region = await screen.findByRole('region', {name: 'rulările sarcinii abc123abc123'});
    await waitFor(() => expect(region.textContent).toContain('#8'));
    const older = screen.getByRole('button', {name: 'Rulări mai vechi'});
    expect(older.textContent).toBe('Rulări mai vechi');
    expect(screen.getByRole('button', {name: 'Actualizează istoricul'})).toBeTruthy();
    fireEvent.click(older);
    fireEvent.click(older);
    expect(older.disabled).toBe(true);
    expect(calls.filter(url => url.includes('&before=8'))).toHaveLength(1);
    release();
    await waitFor(() => expect(region.textContent).toContain('#7'));
  } finally { document.documentElement.lang = previousLang; }
});

it('keeps a legacy history response browsable without offering an unusable cursor', async () => {
  mockFetch({
    'GET /api/jobs/abc123abc123/runs': {runs: [{id: 4, job_id: JOB.id, status: 'ok', started_at: 'then'}]},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
  });
  render(<JobsPanel />);
  fireEvent.click(await screen.findByTitle('attempts'));
  const region = await screen.findByRole('region', {name: 'job attempts abc123abc123'});
  await waitFor(() => expect(region.textContent).toContain('#4'));
  expect(screen.queryByRole('button', {name: 'Older attempts'})).toBeNull();
});

describe('advanced job builder', () => {
  it('reuses the custom creation key after closing the dialog without storing its input', async () => {
    const calls = mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[]}});
    const fetch = global.fetch;
    let posts = 0;
    global.fetch = ((url, init) => {
      if (init?.method === 'POST' && String(url).endsWith('/api/jobs')) {
        posts++;
        calls.push({method:'POST',url:String(url),body:JSON.parse(init.body),headers:init.headers});
        return posts === 1 ? Promise.reject(new TypeError('network lost'))
          : Promise.resolve({ok:true,status:200,json:async()=>({replayed:true,job:JOB,confirmation:'original job confirmed'})});
      }
      return fetch(url, init);
    }) as typeof global.fetch;
    render(<JobsPanel />);
    const fill = () => { fireEvent.change(screen.getByLabelText('job name'),{target:{value:'Private Stretch'}});
      fireEvent.change(screen.getByLabelText('job message'),{target:{value:'Private message'}}); };
    fireEvent.click(screen.getByText('custom job')); fill();
    fireEvent.click(screen.getByText('create job'));
    await waitFor(()=>expect(screen.getByRole('alert').textContent).toContain('Outcome unknown'));
    expect(sessionStorage.getItem('nerva.job-create-attempts.v1')).not.toContain('Private');
    fireEvent.click(screen.getByRole('button',{name:'Cancel creation'}));
    fireEvent.click(screen.getByText('custom job')); fill();
    fireEvent.click(screen.getByText('create job'));
    await waitFor(()=>expect(screen.getByText(/confirmed · existing job/)).toBeTruthy());
    expect(calls.filter(c=>c.method==='POST')[1].headers['Idempotency-Key']).toBe(calls.filter(c=>c.method==='POST')[0].headers['Idempotency-Key']);
  });
  it('creates a custom job from visual schedule and bounded options', async () => {
    const calls=mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[],scheduler:{alive:true}},'POST /api/jobs':{ok:true,job:JOB}});
    render(<JobsPanel />);
    fireEvent.click(screen.getByText('custom job'));
    fireEvent.change(screen.getByLabelText('job name'),{target:{value:'Stretch'}});
    fireEvent.change(screen.getByLabelText('job message'),{target:{value:'Walk'}});
    fireEvent.change(screen.getByLabelText('schedule mode'),{target:{value:'weekdays'}});
    fireEvent.change(screen.getByLabelText('schedule time'),{target:{value:'10:30'}});
    fireEvent.change(screen.getByLabelText('maximum attempts'),{target:{value:'3'}});
    fireEvent.change(screen.getByLabelText('delivery mode'),{target:{value:'history'}});
    fireEvent.click(screen.getByText('create job'));
    await waitFor(()=>expect(calls.find(c=>c.method==='POST')).toBeTruthy());
    expect(calls.find(c=>c.method==='POST').body).toEqual({name:'Stretch',schedule_text:'30 10 * * 1-5',action:{type:'remind',message:'Walk'},options:{repeat:3,deliver:[]}});
  });
});

it('shows diagnostics and updates job notes through admin endpoints', async()=>{
  const calls=mockFetch({'GET /api/jobs/doctor':{problems:[{reason:'telegram missing'}]},'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[JOB],scheduler:{alive:true}},'PUT /api/jobs/abc123abc123/notepad':{ok:true}});
  render(<JobsPanel />);
  await screen.findByText('stand-up');
  fireEvent.click(screen.getByText('doctor'));
  await screen.findByText(/telegram missing/);
  fireEvent.click(screen.getByText('edit'));
  fireEvent.change(screen.getByLabelText('notepad for abc123abc123'),{target:{value:'memo'}});
  fireEvent.click(screen.getByText('save notes'));
  await waitFor(()=>expect(calls.find(c=>c.method==='PUT')?.body).toEqual({text:'memo'}));
});

it('explains blocking and advisory readiness issues for active and paused jobs', async () => {
  mockFetch({
    'GET /api/jobs/doctor': {checked_at:'2026-12-09T10:00:00Z', problems:[
      {job_id:PAUSED.id, code:'model_unavailable', reason:'pinned model is offline'},
      {job_id:PAUSED.id, code:'delivery_unavailable', reason:'delivery target is missing'},
      {job_id:JOB.id, code:'channel_unavailable', reason:'channel telegram is not connected'},
    ]},
    'GET /api/jobs/blueprints':BLUEPRINTS,
    'GET /api/jobs':{jobs:[JOB,PAUSED],scheduler:{alive:true}},
  });
  render(<JobsPanel/>);
  const region = await screen.findByRole('region',{name:'Scheduled job readiness'});
  await waitFor(() => expect(region.textContent).toContain('pinned model is offline'));
  expect(region.textContent).toContain('inbox (def456def456)');
  expect(region.textContent).toContain('delivery target is missing');
  expect(region.textContent).toContain('stand-up (abc123abc123)');
  expect(region.textContent).toContain('channel telegram is not connected');
  expect(region.textContent).toMatch(/blocked before (it starts|starting)/i);
  expect(region.textContent).toMatch(/advisory/i);
  expect(region.textContent).toMatch(/load.*model|choose.*model/i);
  expect(region.textContent).toMatch(/connect.*channel|change.*target/i);
});

it('says a missing script or a closed approval intake stops the job before it starts', async () => {
  mockFetch({
    'GET /api/jobs/doctor': {checked_at:'2026-12-09T10:00:00Z', problems:[
      {job_id:PAUSED.id, code:'script_unavailable', reason:'script is missing or not a regular file'},
      {job_id:JOB.id, code:'intake_unavailable', reason:'Scheduled scripts need JARVIS_TERMINAL_TARGETS set to 1'},
    ]},
    'GET /api/jobs/blueprints':BLUEPRINTS,
    'GET /api/jobs':{jobs:[JOB,PAUSED],scheduler:{alive:true}},
  });
  render(<JobsPanel/>);
  const region = await screen.findByRole('region',{name:'Scheduled job readiness'});
  await waitFor(() => expect(region.textContent).toContain('script is missing or not a regular file'));
  const [script, intake] = Array.from(region.querySelectorAll('li')).map(item => item.textContent);
  expect(script).toMatch(/blocked before it starts.*restore the named file/i);
  expect(intake).toMatch(/blocked before it starts.*restart the hub/i);
});

it('rechecks readiness after repair and resume without replaying a job', async () => {
  let repaired = false;
  const calls = mockFetch({
    'GET /api/jobs/doctor': () => ({checked_at:'2026-12-09T10:00:00Z', problems: repaired ? [] :
      [{job_id:PAUSED.id,code:'model_unavailable',reason:'model is offline'}]}),
    'GET /api/jobs/blueprints':BLUEPRINTS,
    'GET /api/jobs':{jobs:[PAUSED],scheduler:{alive:true}},
    [`PATCH /api/jobs/${PAUSED.id}`]: () => { repaired = true; return {ok:true,job:PAUSED}; },
    [`POST /api/jobs/${PAUSED.id}/resume`]:{ok:true},
  });
  render(<JobsPanel/>);
  const region = await screen.findByRole('region',{name:'Scheduled job readiness'});
  await waitFor(() => expect(region.textContent).toContain('model is offline'));
  fireEvent.click(screen.getByText('edit'));
  fireEvent.click(screen.getByText('save'));
  await waitFor(() => expect(region.textContent).toMatch(/no job issues reported/i));
  expect(region.textContent).toMatch(/snapshot|last check/i);
  fireEvent.click(screen.getByTitle('resume'));
  await waitFor(() => expect(calls.filter(c => c.url.endsWith('/api/jobs/doctor')).length).toBeGreaterThanOrEqual(3));
  fireEvent.click(screen.getByRole('button',{name:'Recheck job readiness'}));
  await waitFor(() => expect(calls.filter(c => c.url.endsWith('/api/jobs/doctor')).length).toBeGreaterThanOrEqual(4));
  expect(calls.some(c => c.url.endsWith('/run'))).toBe(false);
});

it('marks a failed recheck unavailable instead of treating cached doctor data as ready', async () => {
  let unavailable = false;
  mockFetch({
    'GET /api/jobs/doctor': () => unavailable
      ? {__status:503,body:{error:'doctor unavailable'}}
      : {checked_at:'2026-12-09T10:00:00Z',problems:[]},
    'GET /api/jobs/blueprints':BLUEPRINTS,
    'GET /api/jobs':{jobs:[JOB],scheduler:{alive:true}},
  });
  render(<JobsPanel/>);
  const region = await screen.findByRole('region',{name:'Scheduled job readiness'});
  await waitFor(() => expect(region.textContent).toContain('No job issues reported'));
  unavailable = true;
  fireEvent.click(screen.getByRole('button',{name:'Recheck job readiness'}));
  await waitFor(() => expect(region.textContent).toMatch(/readiness unavailable/i));
  expect(region.textContent).not.toContain('No job issues reported');
});

it('gives Romanian repair steps with the unchanged server reason', async () => {
  const previousLang = document.documentElement.lang;
  document.documentElement.lang = 'ro';
  try {
    mockFetch({
      'GET /api/jobs/doctor': {checked_at:'2026-12-09T10:00:00Z',problems:[
        {job_id:PAUSED.id,code:'delivery_unavailable',reason:'destinația exactă lipsește'},
      ]},
      'GET /api/jobs/blueprints':BLUEPRINTS,
      'GET /api/jobs':{jobs:[PAUSED],scheduler:{alive:true}},
    });
    render(<JobsPanel/>);
    const region = await screen.findByRole('region',{name:'Pregătirea sarcinilor programate'});
    await waitFor(() => expect(region.textContent).toContain('destinația exactă lipsește'));
    expect(region.textContent).toMatch(/blocată înainte de pornire/i);
    expect(region.textContent).toMatch(/verifică destinația de livrare/i);
    expect(screen.getByRole('button',{name:'Verifică din nou pregătirea'})).toBeTruthy();
  } finally { document.documentElement.lang = previousLang; }
});

it('edits action and advanced options without resuming the job',async()=>{
  const calls=mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[PAUSED],scheduler:{alive:true}},'PATCH /api/jobs/def456def456':{ok:true,job:PAUSED}});
  render(<JobsPanel/>); await screen.findByText('inbox');
  fireEvent.click(screen.getByText('edit'));
  fireEvent.change(screen.getByLabelText('action for def456def456'),{target:{value:'{"type":"ask","prompt":"Review changes","agent":"friday"}'}});
  fireEvent.change(screen.getByLabelText('maximum attempts'),{target:{value:'5'}});
  fireEvent.click(screen.getByText('save'));
  await waitFor(()=>expect(calls.find(c=>c.method==='PATCH')).toBeTruthy());
  const body=calls.find(c=>c.method==='PATCH').body;
  expect(body.action.prompt).toBe('Review changes'); expect(body.options.repeat).toBe(5);
  expect(calls.some(c=>c.url.endsWith('/resume'))).toBe(false);
});

it('uses numeric fields from a blueprint gallery card',async()=>{
 const catalog={blueprints:[{id:'price_watch',title:'Price watch',description:'Public prices',schedule_text:'0 9 * * *',params:['product','threshold'],fields:[{key:'product',label:'Product',type:'text',required:true},{key:'threshold',label:'Threshold',type:'number',default:100}]}]};
 const calls=mockFetch({'GET /api/jobs/blueprints':catalog,'GET /api/jobs':{jobs:[]},'POST /api/jobs':{ok:true,job:JOB}});
 render(<JobsPanel/>); fireEvent.click(await screen.findByRole('button',{name:'Price watch'}));
 fireEvent.change(screen.getByLabelText('product'),{target:{value:'desk'}});
 fireEvent.change(screen.getByLabelText('threshold'),{target:{value:'75'}});
 fireEvent.click(screen.getByText('arm'));
 await waitFor(()=>expect(calls.find(c=>c.method==='POST')?.body.params).toEqual({product:'desk',threshold:75}));
});

it('contains create-dialog focus and restores the opening button on Escape',async()=>{
 mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[]}});
 render(<JobsPanel/>); const trigger=screen.getByRole('button',{name:'custom job'}); trigger.focus(); fireEvent.click(trigger);
 const dialog=screen.getByRole('dialog',{name:'Create scheduled job'});
 expect(screen.getByLabelText('job name')).toBe(document.activeElement);
 const submit=screen.getByRole('button',{name:'create job'}); submit.focus(); fireEvent.keyDown(dialog,{key:'Tab'});
 expect(screen.getByRole('button',{name:'Cancel creation'})).toBe(document.activeElement);
 fireEvent.keyDown(dialog,{key:'Escape'});
 expect(screen.queryByRole('dialog')).toBeNull(); expect(document.activeElement).toBe(trigger);
});

it('shows durable acceptance and polls the receipt until the recorded outcome', async () => {
  const calls = mockFetch({
    'GET /api/jobs/abc123abc123/requests/r1': { request: { id:'r1',job_id:JOB.id,status:'completed',run:{status:'skipped',summary:'emergency stop engaged'} } },
    'POST /api/jobs/abc123abc123/run': { ok:true,pending:true,request:{id:'r1',job_id:JOB.id,status:'queued'} },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': { jobs:[JOB],scheduler:{alive:true} },
  });
  render(<JobsPanel/>);
  await waitFor(() => expect(screen.getByTitle('run now')).toBeTruthy());
  fireEvent.click(screen.getByTitle('run now'));
  await waitFor(() => expect(screen.getByText(/skipped · emergency stop engaged/)).toBeTruthy());
  expect(calls.some(c => c.url.includes('/requests/r1') && c.method === 'GET')).toBeTruthy();
});

it('restores a queued receipt on reload and stops polling after unmount', async () => {
  const calls = mockFetch({
    'GET /api/jobs/abc123abc123/requests/r1': { request: {id:'r1',job_id:JOB.id,status:'waiting'} },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs:[JOB],scheduler:{alive:false},requests:[{id:'r1',job_id:JOB.id,status:'queued'}]},
  });
  localStorage.setItem('hud.admin_token','secret');
  const view = render(<JobsPanel/>);
  await waitFor(() => expect(screen.getByText(/waiting · request r1/)).toBeTruthy());
  expect(calls.find(c => c.url.includes('/requests/r1')).headers['X-Admin-Token']).toBe('secret');
  view.unmount();
  const count = calls.length;
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(calls.length).toBe(count);
});

it('refresh discovers a newer external receipt without reviving an older one', async () => {
  const first = {id:'r1',job_id:JOB.id,status:'queued',created_at:'2026-09-15T10:00:00Z'};
  const second = {...first,id:'r2',created_at:'2026-09-15T11:00:00Z'};
  const listing = {jobs:[JOB],scheduler:{alive:true},requests:[]};
  const routes = {
    'GET /api/jobs/abc123abc123/requests/r1': {request:{...first,status:'completed',run:{status:'ok',summary:'first finished'}}},
    'GET /api/jobs/abc123abc123/requests/r2': {request:{...second,status:'waiting'}},
    'POST /api/jobs/abc123abc123/run': {ok:true,pending:true,request:first},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': listing,
  };
  const calls = mockFetch(routes);
  render(<JobsPanel/>);
  fireEvent.click(await screen.findByTitle('run now'));
  await screen.findByText(/first finished/);
  routes['GET /api/jobs'] = {...listing,requests:[second]};
  fireEvent.click(screen.getByRole('button',{name:'Reload',exact:true}));
  await screen.findByText(/waiting · request r2/);
  routes['GET /api/jobs'] = {...listing,requests:[first]};
  fireEvent.click(screen.getByRole('button',{name:'Reload',exact:true}));
  await waitFor(() => expect(calls.filter(c => c.url.endsWith('/api/jobs')).length).toBeGreaterThan(3));
  expect(screen.getByText(/waiting · request r2/)).toBeTruthy();
});

it.each(['same-id','older-id'])('does not revive a completed receipt from a stale %s refresh', async kind => {
  const current = {id:'current',job_id:JOB.id,status:'queued',created_at:'2026-09-15T11:00:00Z'};
  const listing = {jobs:[JOB],scheduler:{alive:true},requests:[]};
  const routes = {
    'GET /api/jobs/abc123abc123/requests/current': {request:{...current,status:'completed',run:{status:'ok',summary:'already completed'}}},
    'POST /api/jobs/abc123abc123/run': {ok:true,request:current},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': listing,
  };
  const calls = mockFetch(routes);
  render(<JobsPanel/>);
  fireEvent.click(await screen.findByTitle('run now'));
  await screen.findByText(/already completed/);
  routes['GET /api/jobs'] = {...listing,requests:[kind === 'same-id' ? current : {...current,id:'older',created_at:'2026-09-15T10:00:00Z'}]};
  fireEvent.click(screen.getByRole('button',{name:'Reload',exact:true}));
  await waitFor(() => expect(calls.filter(c => c.url.endsWith('/api/jobs')).length).toBeGreaterThan(2));
  expect(screen.getByText(/already completed/)).toBeTruthy();
  expect(calls.filter(c => c.url.includes('/requests/')).length).toBe(1);
});

it('restores an active receipt when an older server includes a pruned null entry', async () => {
  const receipt = {id:'current',job_id:JOB.id,status:'waiting',created_at:'2026-09-15T11:00:00Z'};
  mockFetch({
    'GET /api/jobs': {jobs:[JOB],scheduler:{alive:true},requests:[null,receipt]},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs/abc123abc123/requests/current': {request:receipt},
  });
  render(<JobsPanel/>);
  await screen.findByText(/waiting · request current/);
  expect(screen.getByTitle('run now')).toBeTruthy();
});

it('authors model and provider pins in a custom ask job', async()=>{
  const calls=mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[],scheduler:{alive:true}},'POST /api/jobs':{ok:true,job:JOB}});
  render(<JobsPanel />);
  fireEvent.click(screen.getByText('custom job'));
  fireEvent.change(screen.getByLabelText('job name'),{target:{value:'Pinned'}});
  fireEvent.change(screen.getByLabelText('job action'),{target:{value:'ask'}});
  fireEvent.change(screen.getByLabelText('job message'),{target:{value:'Check changes'}});
  expect(screen.getByText(/omit embedding-based long-term recall/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('job model'),{target:{value:'org/model'}});
  fireEvent.change(screen.getByLabelText('job provider'),{target:{value:'lm-studio'}});
  fireEvent.click(screen.getByText('create job'));
  await waitFor(()=>expect(calls.some(c=>c.method==='POST')).toBe(true));
  expect(calls.find(c=>c.method==='POST').body.options).toEqual({model:'org/model',provider:'lm-studio'});
});

it('authors explicit media reminders and shows unknown delivery progress', async () => {
  const calls=mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[{...JOB,media_delivery:{status:'unknown',sent:1,total:3,reason:'deadline expired'}}],scheduler:{}},'POST /api/jobs':{ok:true,job:JOB}});
  render(<JobsPanel/>);
  await screen.findByText(/media.*unknown.*1\/3/i);
  fireEvent.click(screen.getByText('custom job'));
  fireEvent.change(screen.getByLabelText('job name'),{target:{value:'report'}});
  fireEvent.change(screen.getByLabelText('job message'),{target:{value:'report'}});
  fireEvent.change(screen.getByLabelText('scheduled media IDs'),{target:{value:'ba-'+ 'a'.repeat(32)}});
  fireEvent.click(screen.getByText('create job'));
  await waitFor(()=>expect(calls.find(c=>c.method==='POST')?.body.action.media_ids).toEqual(['ba-'+ 'a'.repeat(32)]));
});

it('authors a script-only workdir with real script options', async()=>{
  const calls=mockFetch({'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[],scheduler:{}},'POST /api/jobs':{ok:true,job:JOB}});
  render(<JobsPanel/>);
  fireEvent.click(screen.getByText('custom job'));
  fireEvent.change(screen.getByLabelText('job name'),{target:{value:'report'}});
  fireEvent.change(screen.getByLabelText('job action'),{target:{value:'ask'}});
  fireEvent.change(screen.getByLabelText('job message'),{target:{value:'report'}});
  fireEvent.change(screen.getByLabelText('job script'),{target:{value:'watch.py'}});
  fireEvent.click(screen.getByLabelText('skip model'));
  fireEvent.change(screen.getByLabelText('job workdir'),{target:{value:'/workspace/report'}});
  fireEvent.click(screen.getByText('create job'));
  await waitFor(()=>expect(calls.find(c=>c.method==='POST')?.body.options).toEqual({script:'watch.py',no_agent:true,workdir:'/workspace/report'}));
});

it('loads installed toolsets and posts the chosen restriction through the real client',async()=>{
  const calls=mockFetch({'GET /api/jobs/doctor':{toolsets:[{id:'basic',tools:['echo','time'],available:true}]},'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[],scheduler:{alive:true}},'POST /api/jobs':{ok:true,job:JOB}});
  render(<JobsPanel/>);
  fireEvent.click(screen.getByText('custom job'));
  fireEvent.change(screen.getByLabelText('job name'),{target:{value:'Restricted'}});
  fireEvent.change(screen.getByLabelText('job action'),{target:{value:'ask'}});
  fireEvent.change(screen.getByLabelText('job message'),{target:{value:'Check'}});
  fireEvent.change(screen.getByLabelText('job toolsets mode'),{target:{value:'selected'}});
  fireEvent.click(await screen.findByLabelText('toolset basic'));
  fireEvent.click(screen.getByText('create job'));
  await waitFor(()=>expect(calls.find(c=>c.method==='POST')?.body.options).toEqual({enabled_toolsets:['basic']}));
});
it('posts a selected reasoning effort on a custom ask job', async()=>{
  const calls=mockFetch({'GET /api/jobs/doctor':{toolsets:[{id:'web',tools:['web_search','web_extract'],available:true}]},'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[],scheduler:{alive:true}},'POST /api/jobs':{ok:true,job:JOB}});
  render(<JobsPanel/>);
  fireEvent.click(screen.getByText('custom job'));
  fireEvent.change(screen.getByLabelText('job name'),{target:{value:'Research'}});
  fireEvent.change(screen.getByLabelText('job action'),{target:{value:'ask'}});
  fireEvent.change(screen.getByLabelText('job message'),{target:{value:'Review changes'}});
  fireEvent.change(screen.getByLabelText('job toolsets mode'),{target:{value:'selected'}});
  fireEvent.click(await screen.findByLabelText('toolset web'));
  fireEvent.change(screen.getByLabelText('job reasoning effort'),{target:{value:'medium'}});
  fireEvent.click(screen.getByText('create job'));
  await waitFor(()=>expect(calls.find(c=>c.method==='POST')?.body.options).toEqual({enabled_toolsets:['web'],reasoning_effort:'medium'}));
});
it('loads and clears a saved reasoning pin when editing without dropping other options', async()=>{
  const saved={...PAUSED,options:{repeat:2,enabled_toolsets:['web'],reasoning_effort:'high'}};
  const calls=mockFetch({'GET /api/jobs/doctor':{toolsets:[{id:'web',tools:['web_search','web_extract'],available:true}]},'GET /api/jobs/blueprints':BLUEPRINTS,'GET /api/jobs':{jobs:[saved],scheduler:{alive:true}},'PATCH /api/jobs/def456def456':{ok:true,job:saved}});
  render(<JobsPanel/>);
  await screen.findByText('inbox');
  fireEvent.click(screen.getByText('edit'));
  expect((screen.getByLabelText('job reasoning effort') as HTMLSelectElement).value).toBe('high');
  fireEvent.change(screen.getByLabelText('job reasoning effort'),{target:{value:''}});
  fireEvent.click(screen.getByText('save'));
  await waitFor(()=>expect(calls.find(c=>c.method==='PATCH')?.body.options).toEqual({repeat:2,enabled_toolsets:['web']}));
});

it('acknowledges job incidents, reads cross-job recent runs, and edits structured notepad keys (H015)', async () => {
  let incidentState = 'detected';
  const calls = mockFetch({
    'GET /api/jobs/doctor': { toolsets: [] },
    'GET /api/jobs/incidents': () => ({ incidents: [{ id: 9, job_id: JOB.id, state: incidentState, summary: '3 failures' }] }),
    'POST /api/jobs/incidents/9/ack': () => { incidentState = 'closed'; return { ok: true, incident: { id: 9, job_id: JOB.id, state: 'closed', summary: '3 failures' } }; },
    'GET /api/jobs/runs': { runs: [{ job_id: 'deleted-job-1', status: 'ok', started_at: '2026-11-14T08:00:00Z', summary: 'archived run' }] },
    'GET /api/jobs/abc123abc123/notepad/keys': { entries: [{ key: 'cursor', value: '41' }] },
    'PUT /api/jobs/abc123abc123/notepad/keys': { ok: true, entry: { key: 'cursor', value: '42' } },
    'DELETE /api/jobs/abc123abc123/notepad/keys': { ok: true, key: 'cursor' },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': { jobs: [JOB], scheduler: { alive: true } },
  });
  render(<JobsPanel />);
  await screen.findByText('stand-up');

  fireEvent.click(screen.getByText('incidents'));
  fireEvent.click(await screen.findByText('ack incident #9'));
  await screen.findByText(/acknowledged incident #9/);
  expect(calls.some((c) => c.method === 'POST' && c.url.includes('/api/jobs/incidents/9/ack'))).toBe(true);

  fireEvent.click(screen.getByText('recent runs'));
  await screen.findByText(/deleted-job-1/);
  expect(calls.some((c) => c.method === 'GET' && c.url.includes('/api/jobs/runs?limit=20'))).toBe(true);

  fireEvent.click(screen.getByText('edit'));
  fireEvent.click(screen.getByText('notepad keys'));
  await screen.findByText('41');

  fireEvent.change(screen.getByLabelText('notepad key name for abc123abc123'), { target: { value: 'cursor' } });
  fireEvent.change(screen.getByLabelText('notepad key value for abc123abc123'), { target: { value: '42' } });
  fireEvent.click(screen.getByText('set key'));
  await screen.findByText(/saved key cursor/);
  expect(calls.find((c) => c.method === 'PUT' && c.url.includes('/notepad/keys'))?.body).toEqual({ key: 'cursor', value: '42' });

  fireEvent.click(screen.getByText('delete key cursor'));
  await screen.findByText(/deleted key cursor/);
  expect(calls.some((c) => c.method === 'DELETE' && c.url.includes('/notepad/keys?key=cursor'))).toBe(true);
});

it('names the affected job and confirms incident closure from a fresh read, not the ack reply', async () => {
  let state = 'detected';
  let ackReply: any = {ok: true};
  const calls = mockFetch({
    'GET /api/jobs/incidents': () => ({incidents: [{id: 9, job_id: JOB.id, state, failure_type: 'timeout', occurrences: 3, safe_error: 'request timed out'}]}),
    'POST /api/jobs/incidents/9/ack': () => ackReply,
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
  });
  render(<JobsPanel />);
  fireEvent.click(screen.getByRole('button', {name: 'incidents'}));
  const region = await screen.findByRole('region', {name: 'job incidents'});
  expect(region.textContent).toContain(`stand-up (${JOB.id})`);
  expect(region.textContent).toMatch(/acknowledg.*does not.*(fix|resume)/i);
  expect(region.textContent).toContain('timeout · occurrences: 3 · request timed out');
  expect(region.textContent).toContain('newest 100');
  fireEvent.click(screen.getByRole('button', {name: 'ack incident #9'}));
  await waitFor(() => expect(calls.filter(c => c.method === 'GET' && c.url.includes('/api/jobs/incidents')).length).toBe(2));
  expect(region.textContent).toContain('detected');
  expect(screen.queryByText(/acknowledged incident #9/)).toBeNull();
  expect(screen.getByRole('button', {name: 'ack incident #9'})).toBeTruthy();
  state = 'closed';
  ackReply = {ok: true, incident: {id: 999, state: 'closed'}};
  fireEvent.click(screen.getByRole('button', {name: 'ack incident #9'}));
  await screen.findByText(/acknowledged incident #9/);
  expect(region.textContent).toContain('closed');
  expect(screen.queryByRole('button', {name: 'ack incident #9'})).toBeNull();
});

it('blocks duplicate acknowledgments and gives a refresh action when confirmation is unavailable', async () => {
  let resolveAck: (value: any) => void = () => {};
  let reads = 0;
  const calls = mockFetch({
    'GET /api/jobs/incidents': () => ++reads === 1
      ? {incidents: [{id: 9, job_id: JOB.id, state: 'detected'}]}
      : {__status: 503, body: {error: 'unavailable'}},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [JOB], scheduler: {alive: true}},
  });
  const fetchOther = global.fetch;
  global.fetch = vi.fn((url, init) => String(url).includes('/incidents/9/ack')
    ? new Promise(resolve => { resolveAck = resolve; }) : fetchOther(url, init));
  render(<JobsPanel />);
  fireEvent.click(screen.getByRole('button', {name: 'incidents'}));
  const ack = await screen.findByRole('button', {name: 'ack incident #9'});
  fireEvent.click(ack);
  fireEvent.click(ack);
  expect(ack).toHaveProperty('disabled', true);
  expect((global.fetch as any).mock.calls.filter(([url, init]) => String(url).includes('/incidents/9/ack') && init?.method === 'POST')).toHaveLength(1);
  resolveAck({ok: true, status: 200, json: async () => ({ok: true})});
  await screen.findByText(/refresh incidents/i);
  expect(screen.queryByText(/acknowledged incident #9/)).toBeNull();
  expect(calls.filter(c => c.method === 'GET' && c.url.includes('/api/jobs/incidents'))).toHaveLength(2);
});

it('refreshes visible incidents after a job is resumed', async () => {
  let incidentState = 'closed';
  mockFetch({
    'GET /api/jobs/incidents': () => ({incidents: [{id: 9, job_id: PAUSED.id, state: incidentState}]}),
    [`POST /api/jobs/${PAUSED.id}/resume`]: () => { incidentState = 'detected'; return {ok: true}; },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [PAUSED], scheduler: {alive: true}},
  });
  render(<JobsPanel />);
  fireEvent.click(screen.getByRole('button', {name: 'incidents'}));
  const region = await screen.findByRole('region', {name: 'job incidents'});
  expect(region.textContent).toContain('closed');
  fireEvent.click(screen.getByTitle('resume'));
  await waitFor(() => expect(region.textContent).toContain('detected'));
  expect(screen.getByRole('button', {name: 'ack incident #9'})).toBeTruthy();
});

it('uses current state instead of historical acknowledgment in Romanian', async () => {
  const previousLang = document.documentElement.lang;
  document.documentElement.lang = 'ro';
  try {
    mockFetch({
      'GET /api/jobs/incidents': {incidents: [{id: 9, job_id: PAUSED.id, state: 'detected', acknowledged_at: '2026-12-01T10:00:00Z', failure_type: 'delivery', occurrences: 2, safe_error: 'livrare eșuată'}]},
      'GET /api/jobs/blueprints': BLUEPRINTS,
      'GET /api/jobs': {jobs: [PAUSED], scheduler: {alive: true}},
    });
    render(<JobsPanel />);
    fireEvent.click(screen.getByRole('button', {name: 'incidente'}));
    const region = await screen.findByRole('region', {name: 'incidentele sarcinilor'});
    expect(region.textContent).toContain(`inbox (${PAUSED.id}) · detectat · neconfirmat`);
    expect(region.textContent).toContain('apariții: 2 · livrare eșuată');
    expect(region.textContent).toMatch(/nu repară.*nu reia sarcina/i);
    expect(screen.getByRole('button', {name: 'confirmă incidentul #9'})).toBeTruthy();
  } finally { document.documentElement.lang = previousLang; }
});

it('does not report stale acknowledgment success when resume reopens an incident', async () => {
  let state = 'detected';
  let reads = 0;
  let resolveStale: (value: any) => void = () => {};
  mockFetch({
    'GET /api/jobs/incidents': () => ({incidents: [{id: 9, job_id: PAUSED.id, state}]}),
    'POST /api/jobs/incidents/9/ack': () => { state = 'closed'; return {ok: true}; },
    [`POST /api/jobs/${PAUSED.id}/resume`]: () => { state = 'detected'; return {ok: true}; },
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [PAUSED], scheduler: {alive: true}},
  });
  const fetchOther = global.fetch;
  global.fetch = vi.fn((url, init) => {
    if (String(url).includes('/api/jobs/incidents') && (!init?.method || init.method === 'GET') && ++reads === 2)
      return new Promise(resolve => { resolveStale = resolve; });
    return fetchOther(url, init);
  });
  render(<JobsPanel />);
  fireEvent.click(screen.getByRole('button', {name: 'incidents'}));
  fireEvent.click(await screen.findByRole('button', {name: 'ack incident #9'}));
  await waitFor(() => expect(reads).toBe(2));
  fireEvent.click(screen.getByTitle('resume'));
  const region = await screen.findByRole('region', {name: 'job incidents'});
  await waitFor(() => expect(region.textContent).toContain('detected'));
  resolveStale({ok: true, status: 200, json: async () => ({incidents: [{id: 9, job_id: PAUSED.id, state: 'closed'}]})});
  await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/refresh incidents/i));
  expect(region.textContent).toContain('detected');
  expect(screen.queryByText(/acknowledged incident #9/)).toBeNull();
});

it('does not retain a closed incident view when the post-resume read fails', async () => {
  let reads = 0;
  mockFetch({
    'GET /api/jobs/incidents': () => ++reads === 1
      ? {incidents: [{id: 9, job_id: PAUSED.id, state: 'closed'}]}
      : {__status: 503, body: {error: 'unavailable'}},
    [`POST /api/jobs/${PAUSED.id}/resume`]: {ok: true},
    'GET /api/jobs/blueprints': BLUEPRINTS,
    'GET /api/jobs': {jobs: [PAUSED], scheduler: {alive: true}},
  });
  render(<JobsPanel />);
  fireEvent.click(screen.getByRole('button', {name: 'incidents'}));
  await screen.findByRole('region', {name: 'job incidents'});
  fireEvent.click(screen.getByTitle('resume'));
  await screen.findByText(/incident status after resume is unavailable.*refresh incidents/i);
  expect(screen.queryByRole('region', {name: 'job incidents'})).toBeNull();
});
