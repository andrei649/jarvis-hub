// @ts-nocheck
/* Self-Improvement dashboard panel — reads the real aggregation endpoint
   (/api/self-improvement/status, admin-guarded) and renders per-subsystem
   on/off state plus the enable-bundle action. fetch is mocked, like
   governance-posture-panel.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SelfImprovementPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

const STATUS_PAYLOAD = {
  available: true,
  errors: { window_hours: 48, active_groups: 2, top: [] },
  observer: { enabled: true, probes: 2, tracked: 1, unhealthy: [] },
  cognition: { enabled: true, review_enabled: true, available: true, reviews_today: 0, cut_offs_today: 0,
    daily_budget: 20, last_review_at: null, last_review: null },
  acquisition: { enabled: false, status: 'disabled', states: {}, reuse: {} },
  ambient: { enabled: false, status: 'disabled', monitors: 0 },
  tech_scout: { enabled: false, available: true, last_run: null, queries: [], total_seen: 0 },
};

describe('SelfImprovementPanel — the self-improvement dashboard is live', () => {
  it('GETs /api/self-improvement/status and shows per-subsystem state', async () => {
    const fn = mockFetch(STATUS_PAYLOAD);
    render(<SelfImprovementPanel />);
    await waitFor(() => expect(screen.getByText('2 groups')).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/self-improvement/status'))).toBe(true);
    expect(screen.getByText('never run')).toBeTruthy();
  });

  it('offers the enable-bundle action when a subsystem is off, and posts on click', async () => {
    mockFetch(STATUS_PAYLOAD);
    render(<SelfImprovementPanel />);
    await waitFor(() => expect(screen.getByText('enable bundle')).toBeTruthy());

    const postFn = vi.fn().mockResolvedValue({
      ok: true, status: 200,
      json: async () => ({ applied: { cognition: { enabled: true, review_enabled: true } } }),
    });
    global.fetch = postFn;
    fireEvent.click(screen.getByText('enable bundle'));
    await waitFor(() => expect(postFn.mock.calls.some((c) => String(c[0]).includes('/api/self-improvement/enable'))).toBe(true));
  });

  it('hides the enable-bundle action once every subsystem is already on', async () => {
    mockFetch({
      ...STATUS_PAYLOAD,
      acquisition: { ...STATUS_PAYLOAD.acquisition, enabled: true },
      ambient: { ...STATUS_PAYLOAD.ambient, enabled: true },
      tech_scout: { ...STATUS_PAYLOAD.tech_scout, enabled: true },
    });
    render(<SelfImprovementPanel />);
    await waitFor(() => expect(screen.getByText('2 groups')).toBeTruthy());
    expect(screen.queryByText('enable bundle')).toBeNull();
  });

  const OTHERS_ON = {
    ...STATUS_PAYLOAD,
    acquisition: { ...STATUS_PAYLOAD.acquisition, enabled: true },
    ambient: { ...STATUS_PAYLOAD.ambient, enabled: true },
    tech_scout: { ...STATUS_PAYLOAD.tech_scout, enabled: true },
  };

  it.each([
    ['cognition', { enabled: false, review_enabled: false }, 'Cognition is switched off'],
    ['the per-turn review', { enabled: true, review_enabled: false }, 'the per-turn review is switched off'],
  ])('keeps offering the bundle, and says why, when only %s is off', async (_name, flags, said) => {
    mockFetch({ ...OTHERS_ON, cognition: { ...STATUS_PAYLOAD.cognition, ...flags } });
    render(<SelfImprovementPanel />);
    await waitFor(() => expect(screen.getByText('enable bundle')).toBeTruthy());
    expect(screen.getByText('learning loop')).toBeTruthy();
    expect(screen.getByText(new RegExp(said))).toBeTruthy();
  });

  it('says why the learning loop did nothing, and today\'s count against the limit', async () => {
    mockFetch({ ...OTHERS_ON, cognition: { ...STATUS_PAYLOAD.cognition, reviews_today: 20, last_review_at: 1766570000,
      last_review: { ran: false, reason: 'daily_budget', trigger: 'turn', kept: 0, ts: 1766580000 } } });
    render(<SelfImprovementPanel />);
    await waitFor(() => expect(screen.getByText('20/20 reviews today')).toBeTruthy());
    expect(screen.getByText(/the daily limit was reached/)).toBeTruthy();
    expect(screen.queryByText('enable bundle')).toBeNull();
  });
});
