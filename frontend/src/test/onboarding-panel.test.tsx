// @ts-nocheck
/* H23.20 — the Console OnboardingPanel reads the first-run wizard state
   (GET /api/onboarding/wizard) and renders the steps + cold-start hint + a mark-done
   control (POST /api/onboarding/funnel). fetch is mocked, like network-monitor.test.tsx. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { CommandCenterPanel, FirstRunGate, OnboardingPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(payload) {
  const fn = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload });
  global.fetch = fn;
  return fn;
}

const STEPS = [['intro', 'Welcome to Nerva'], ['model', 'Connect a model'], ['test_chat', 'Say hello'],
  ['autonomy', 'Set your autonomy budget'], ['product_posture', 'Choose product posture']]
  .map(([key, title]) => ({ key, title }));
const CENTER = {
  install: { ready: true }, model: { ready: false }, starter_outcomes: [],
  wizard: { steps: STEPS, completed: ['intro'], complete: false, hint: null },
  first_actions: [{ key: 'say_hello', title: 'Say hello', kind: 'chat', path: '/chat', ready: true, reason: null }],
};
const funnel = (fn) => fn.mock.calls.filter(([url]) => String(url).includes('/api/onboarding/funnel'))
  .map(([, init]) => JSON.parse(init.body));

describe('opening a first-run step records its start (GAP-0)', () => {
  it.each(STEPS.map((s) => [s.key, s.title]))('the Onboarding page records %s and goes to its page', async (key, title) => {
    window.history.replaceState({}, '', '/v2/console/onboarding');
    const fn = mockFetch({ steps: STEPS, completed: [], complete: false, hint: null });
    render(<OnboardingPanel />);
    const link = await screen.findByRole('link', { name: `open ${title}` });
    expect(funnel(fn)).toEqual([]);                             // seeing the list opens nothing
    const target = link.getAttribute('href');
    fireEvent.click(link);
    expect(funnel(fn)).toEqual([{ step: key, event: 'start' }]);
    expect(window.location.pathname).toBe(target);
  });

  it('the first-run gate records the step and steps aside without being dismissed for good', async () => {
    const fn = mockFetch(CENTER);
    const onClose = vi.fn();
    render(<FirstRunGate onClose={onClose} />);
    fireEvent.click(await screen.findByRole('link', { name: 'open Connect a model' }));
    expect(funnel(fn)).toEqual([{ step: 'model', event: 'start' }]);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(localStorage.length).toBe(0);
    expect(screen.queryByRole('link', { name: 'open Welcome to Nerva' })).toBeNull();   // already done
  });

  it('"Say hello" that never gets an answer has started and is not complete', async () => {
    const fn = vi.fn(async (url) => (String(url).includes('/chat')
      ? { ok: false, status: 503, json: async () => ({}) }
      : { ok: true, status: 200, json: async () => CENTER }));
    global.fetch = fn as any;
    render(<CommandCenterPanel />);
    fireEvent.click(await screen.findByText('run'));
    await screen.findByText(/chat failed/);
    expect(funnel(fn)).toEqual([{ step: 'test_chat', event: 'start' }]);
  });
});

describe('OnboardingPanel (H23.20) — first-run wizard state', () => {
  it('GETs the wizard, marks completed steps, and offers "done" on the rest', async () => {
    const fn = mockFetch({
      steps: [{ key: 'intro', title: 'Welcome to Nerva' }, { key: 'model', title: 'Connect a model' }],
      completed: ['intro'], complete: false, model_ready: true, hint: null,
    });
    render(<OnboardingPanel />);
    await waitFor(() => expect(screen.getByText(/Welcome to Nerva/)).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/onboarding/wizard'))).toBe(true);
    expect(screen.getByText('1/2')).toBeTruthy();              // progress (1 of 2 done)
    expect(screen.getByText(/Connect a model/)).toBeTruthy();
    expect(screen.getByText('done')).toBeTruthy();             // mark-done on the incomplete step
  });

  it('surfaces the cold-start hint when no model backend is reachable', async () => {
    mockFetch({
      steps: [{ key: 'model', title: 'Connect a model' }], completed: [], complete: false,
      model_ready: false, hint: 'No model backend reachable — start LM Studio or Ollama.',
    });
    render(<OnboardingPanel />);
    await waitFor(() => expect(screen.getByText(/No model backend reachable/)).toBeTruthy());
  });
});
