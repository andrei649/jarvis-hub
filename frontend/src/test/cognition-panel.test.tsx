// @ts-nocheck
/* DRA-15 (H21 cognition cut) — the six user-tier cognition reads
   (/api/cognition/status|honesty|personality|memory|learning|ensemble) shipped with no
   client caller anywhere, so the whole H21 subsystem was invisible from the Console.
   These pin (a) that all six are actually fetched, (b) that a disabled subsystem renders
   as disabled rather than blank, (c) that a module reporting available:false renders an
   explicit "unavailable" instead of a silent 0, and (d) that the panel is reachable from
   the Observe section. fetch is mocked (like pending-skills-panel.test.tsx). */
import { resetClock, setClockLanguage, setOwnerZone } from '../clock';
import { CONSOLE_PANELS } from '../console-routes';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { CognitionPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

const PATHS = [
  '/api/cognition/status',
  '/api/cognition/honesty',
  '/api/cognition/personality',
  '/api/cognition/memory',
  '/api/cognition/learning',
  '/api/cognition/ensemble',
];

function mockApi(map) {
  const fn = vi.fn().mockImplementation((url) => {
    const payload = map[String(url)] ?? {};
    return Promise.resolve({ ok: true, status: 200, json: async () => payload });
  });
  global.fetch = fn;
  return fn;
}

const ALL_OFF = {
  '/api/cognition/status': {
    enabled: false, available: true,
    flags: { honesty_enabled: false, affect_enabled: false, memory_enabled: false,
             learning_enabled: false, personality_enabled: false, review_enabled: false },
    modules: ['honesty', 'memory'],
  },
  '/api/cognition/honesty': { available: true, sycophancy_index: 0.8, alerting: true, threshold: 0.6, n: 12 },
  '/api/cognition/personality': { available: true, agents: ['jarvis', 'vision'] },
  '/api/cognition/memory': { available: true, core: 4, user_core: 2, embed_version: 'v3', tiers: {} },
  '/api/cognition/learning': { available: true, kc_count: 7, corrections: 1 },
  '/api/cognition/ensemble': { available: false },
};

describe('CognitionPanel — the H21 subsystem is readable from the Console', () => {
  it('fetches every one of the six cognition reads', async () => {
    const fn = mockApi(ALL_OFF);
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('COGNITION (H21)')).toBeTruthy());
    for (const p of PATHS) {
      await waitFor(() => expect(fn.mock.calls.some((c) => String(c[0]) === p)).toBe(true));
    }
  });

  it('renders a disabled subsystem as disabled (SEED chip + off flags), not blank', async () => {
    mockApi(ALL_OFF);
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('SEED')).toBeTruthy());
    // one row per sub-flag, each reading "off"
    await waitFor(() => expect(screen.getAllByText('off').length).toBeGreaterThanOrEqual(6));
    expect(screen.getByText('honesty')).toBeTruthy();
    expect(screen.getByText('review')).toBeTruthy();
    expect(screen.getByText('0/6 on')).toBeTruthy();
  });

  it('renders the honesty index and its alerting state', async () => {
    mockApi(ALL_OFF);
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('sycophancy 0.80')).toBeTruthy());
    expect(screen.getByText('alerting')).toBeTruthy();
    expect(screen.getByText('12 sample(s)')).toBeTruthy();
    // the other modules' real numbers, not placeholders
    expect(screen.getByText('2 persona(s)')).toBeTruthy();
    expect(screen.getByText('core 4 · user 2')).toBeTruthy();
    expect(screen.getByText('7 kc')).toBeTruthy();
  });

  it('says "unavailable" for a module that reports available:false instead of showing 0', async () => {
    mockApi(ALL_OFF);
    render(<CognitionPanel />);
    // ensemble is available:false in the fixture
    await waitFor(() => expect(screen.getByText('unavailable')).toBeTruthy());
    expect(screen.queryByText('0 agent(s) · diversity 0')).toBeNull();
  });

  it('renders the master flag as live when cognition is switched on', async () => {
    mockApi({ ...ALL_OFF, '/api/cognition/status': {
      enabled: true, available: true,
      flags: { honesty_enabled: true, affect_enabled: false, memory_enabled: true,
               learning_enabled: false, personality_enabled: false, review_enabled: false },
      modules: ['honesty', 'memory'],
    } });
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('LIVE')).toBeTruthy());
    expect(screen.getByText('2/6 on')).toBeTruthy();
  });

  const ON = { enabled: true, available: true, modules: ['learning'],
    flags: { honesty_enabled: false, affect_enabled: false, memory_enabled: true, learning_enabled: true,
             personality_enabled: false, review_enabled: true } };
  const learning = (review) => ({ ...ALL_OFF, '/api/cognition/status': ON,
    '/api/cognition/learning': { available: true, kc_count: 7, corrections: 1, review: { available: true, ...review } } });

  it('shows the reviews of today and says in a plain sentence that no local model answered', async () => {
    mockApi(learning({ reviews_today: 3, daily_budget: 20, last_review_at: 1766570000,
      last_outcome: { ran: false, reason: 'llm_error', trigger: 'turn', kept: 0, ts: 1766580000 } }));
    setOwnerZone('Asia/Tokyo'); setClockLanguage('en');
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('3/20 reviews today')).toBeTruthy());
    const said = screen.getByText(/needs a local model and none answered/).textContent;
    expect(said).toContain('24/12/2025, 21:40:00)');          // 12:40 UTC on the owner's clock
    expect(said).toContain('Last review: 24/12/2025, 18:53:20');
    expect(said).not.toContain('llm_error');
    resetClock();
  });

  it.each([
    ['daily_budget', /the daily limit was reached/], ['reviews_off', /the daily limit is set to 0/],
    ['daily_budget_cut_off', /cut off or left malformed/], ['review_cut_off', /spent its whole answer thinking/],
    ['review_unparsed', /cut off or malformed/], ['llm_timeout', /did not finish in time/],
    ['superseded', /a new message arrived/], ['reply_failed', /error message/], ['approvals_off', /approval mode is off/],
    ['no_tools', /learning\.review_tools/], ['paused', /emergency stop/],
    ['images', /holds an image/], ['imported', /was imported/], ['something_new', /something_new/],
  ])('has a sentence for %s', async (reason, words) => {
    mockApi(learning({ reviews_today: 0, daily_budget: 20, last_outcome: { ran: false, reason, trigger: 'turn', ts: 1766580000 } }));
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText(words)).toBeTruthy());
    expect(screen.getByText(/No turn has been reviewed since the hub started/)).toBeTruthy();
  });

  it('says what a review that ran kept, and when nothing was reviewed yet', async () => {
    mockApi(learning({ reviews_today: 1, daily_budget: 20, last_review_at: 1766580000,
      last_outcome: { ran: true, reason: '', trigger: 'refine', kept: 2, ts: 1766580000 } }));
    const first = render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText(/2 change\(s\) kept or put up for approval/)).toBeTruthy());
    expect(screen.getByText(/asked for with \/refine/)).toBeTruthy();
    first.unmount();
    mockApi(learning({ reviews_today: 0, daily_budget: 20, last_outcome: null }));
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText('No turn has been reviewed since the hub started.')).toBeTruthy());
  });

  it('reads the reason from an older hub that only sends the last result', async () => {
    mockApi(learning({ reviews_today: 0, last_result: { ran: false, reason: 'llm_error', actions: [] } }));
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText(/needs a local model and none answered/)).toBeTruthy());
    expect(screen.getByText('0 reviews today')).toBeTruthy();
  });

  it('says the loop is off when it is off, next to what it last did', async () => {
    mockApi({ ...learning({ reviews_today: 0, daily_budget: 20, last_outcome: null }),
      '/api/cognition/status': ALL_OFF['/api/cognition/status'] });
    render(<CognitionPanel />);
    await waitFor(() => expect(screen.getByText(/The learning loop is off: Cognition is switched off/)).toBeTruthy());
  });

  it('is registered in the Observe section so the Console can reach it', () => {
    const observe = CONSOLE_PANELS.filter(panel => panel.group === 'Observe').map(panel => panel.component);
    expect(observe).toContain('CognitionPanel');
  });
});
