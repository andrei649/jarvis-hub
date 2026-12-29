// @ts-nocheck
/* 0.19 — the First-Run Command Center panel reads GET /api/onboarding/command-center
   (install health + model + wizard + honest first actions in one fetch). fetch is
   mocked (like comms-rate-panel.test.tsx). Asserts the wiring, the install/model
   truth rows, that a ready "say hello" action drives a real /chat turn + records the
   test_chat funnel step, and that a held action shows its reason instead of a button. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { CommandCenterPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

const WARM = {
  install: { ready: true, version: '0.11.0', checks: { agents_loaded: 17 } },
  model: {
    backend: 'lm-studio',
    active_provider: 'lm-studio',
    active_model: 'gemma-local',
    configured_model: 'gemma-local',
    resident_models: [{ provider: 'lm-studio', id: 'gemma-local' }],
    residency_state: 'known',
    route: 'local',
    ready: true,
    cloud_configured: false,
  },
  wizard: {
    steps: [{ key: 'intro', title: 'Welcome' }, { key: 'test_chat', title: 'Say hello' }],
    completed: ['intro'], complete: false, hint: null,
  },
  first_actions: [
    { key: 'say_hello', title: 'Say hello', kind: 'chat', path: '/chat', ready: true, reason: null },
    { key: 'morning_brief', title: 'Get your morning brief', kind: 'get', path: '/autonomy/brief', ready: true, reason: null },
    { key: 'index_docs', title: 'Chat with a folder of your docs', kind: 'post', path: '/api/local-docs/index', ready: false, folders: [], reason: 'no folder configured — set local_docs.folders in Admin → settings' },
  ],
  starter_outcomes: [
    { key: 'plan_my_day', title: 'Plan my day', status: 'live', setup: null, privacy: 'third_party_account', changes: 'none' },
    { key: 'private_documents', title: 'Use my private documents', status: 'needs_setup', setup: 'Choose a local folder in Settings.', privacy: 'local_storage_cloud_model', changes: 'none' },
  ],
};

function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url, opts) => {
    const path = String(url);
    const hit = Object.entries(routes).find(([p]) => path.includes(p));
    const payload = hit ? (typeof hit[1] === 'function' ? hit[1](opts) : hit[1]) : {};
    return Promise.resolve({ ok: true, status: 200, json: async () => payload });
  });
  global.fetch = fn;
  return fn;
}

describe('CommandCenterPanel — one screen: install health + model + first actions', () => {
  it('GETs the command-center read and renders the truth rows', async () => {
    const fn = mockFetch({ '/api/onboarding/command-center': WARM });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText(/v0\.11\.0/)).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/onboarding/command-center'))).toBe(true);
    expect(screen.getByText(/✓ ready/)).toBeTruthy();          // install health
    expect(screen.getByText('gemma-local · loaded')).toBeTruthy(); // model truth
    expect(screen.getByText('LIVE')).toBeTruthy();              // honesty chip
  });

  it('labels runnable, configured-only, unknown, and cloud routes honestly', async () => {
    const resident = {
      ...WARM,
      model: {
        backend: 'lm-studio',
        active_provider: 'lm-studio',
        active_model: 'qwen3.5:0.8b',
        configured_model: 'qwen3.5:0.8b',
        resident_models: [{ provider: 'lm-studio', id: 'qwen3.5:0.8b' }],
        residency_state: 'known',
        route: 'local',
        ready: true,
        cloud_configured: false,
      },
    };
    mockFetch({ '/api/onboarding/command-center': resident });
    const mounted = render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('qwen3.5:0.8b · loaded')).toBeTruthy());
    mounted.unmount();

    const configuredOnly = {
      ...WARM,
      model: {
        backend: 'lm-studio',
        active_provider: null,
        active_model: null,
        configured_model: 'minimax/minimax-m2.7',
        resident_models: [],
        residency_state: 'known',
        route: 'local',
        ready: false,
        cloud_configured: false,
      },
    };
    mockFetch({ '/api/onboarding/command-center': configuredOnly });
    const configuredMount = render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('minimax/minimax-m2.7 · configured, not loaded')).toBeTruthy();
    });
    configuredMount.unmount();

    const unknown = {
      ...configuredOnly,
      model: { ...configuredOnly.model, residency_state: 'unknown', ready: null },
    };
    mockFetch({ '/api/onboarding/command-center': unknown });
    const unknownMount = render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('minimax/minimax-m2.7 · residency unknown')).toBeTruthy();
    });
    unknownMount.unmount();

    const cloud = {
      ...WARM,
      model: {
        backend: 'gemini',
        active_provider: 'gemini',
        active_model: 'gemini-2.5-flash',
        configured_model: 'minimax/minimax-m2.7',
        resident_models: [],
        residency_state: 'offline',
        route: 'cloud-flash',
        ready: true,
        cloud_configured: true,
      },
    };
    mockFetch({ '/api/onboarding/command-center': cloud });
    const cloudMount = render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('gemini-2.5-flash · cloud ready')).toBeTruthy();
    });
    cloudMount.unmount();

    const missingResident = {
      ...resident,
      model: { ...resident.model, resident_models: [] },
    };
    mockFetch({ '/api/onboarding/command-center': missingResident });
    const missingResidentMount = render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('qwen3.5:0.8b · configured, not loaded')).toBeTruthy();
    });
    missingResidentMount.unmount();

    const unsafeCloud = {
      ...cloud,
      model: {
        ...cloud.model,
        active_model: 'gemini-pretender',
        configured_model: 'gemini-pretender',
        route: 'not-cloud',
      },
    };
    mockFetch({ '/api/onboarding/command-center': unsafeCloud });
    const unsafeRouteMount = render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('gemini-pretender · configured, not loaded')).toBeTruthy();
    });
    unsafeRouteMount.unmount();

    const sentinel = {
      ...cloud,
      model: { ...cloud.model, active_model: 'none', configured_model: 'none' },
    };
    mockFetch({ '/api/onboarding/command-center': sentinel });
    render(<CommandCenterPanel />);
    await waitFor(() => {
      expect(screen.getByText('no runnable model')).toBeTruthy();
    });
    expect(screen.queryByText(/none · (loaded|cloud ready)/)).toBeNull();
  });

  it('a held action shows its reason, never a run button', async () => {
    mockFetch({ '/api/onboarding/command-center': WARM });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText(/no folder configured/)).toBeTruthy());
    // only the ready say_hello action gets a run button
    expect(screen.getAllByText('run').length).toBe(1);
  });

  it('renders consumer outcomes with live/setup, privacy, and effect truth', async () => {
    mockFetch({ '/api/onboarding/command-center': WARM });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('Plan my day')).toBeTruthy());
    expect(screen.getByText('Use my private documents')).toBeTruthy();
    expect(screen.getByText('READY NOW')).toBeTruthy();
    expect(screen.getByText('NEEDS SETUP')).toBeTruthy();
    expect(screen.getByText('stored locally · cloud model may receive context')).toBeTruthy();
    expect(screen.getAllByText('read-only')).toHaveLength(2);
    expect(screen.getByText('Choose a local folder in Settings.')).toBeTruthy();
  });

  it('labels private documents as staying local on a local model route', async () => {
    const localDocuments = {
      ...WARM,
      starter_outcomes: [
        { key: 'private_documents', title: 'Use my private documents', status: 'live', setup: null, privacy: 'local_only', changes: 'none' },
      ],
    };
    mockFetch({ '/api/onboarding/command-center': localDocuments });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('Use my private documents')).toBeTruthy());
    expect(screen.getByText('stays local')).toBeTruthy();
    expect(screen.getByText('read-only')).toBeTruthy();
  });

  it('qualifies connected data when a cloud model may receive it', async () => {
    const cloudConnectedData = {
      ...WARM,
      starter_outcomes: [
        { key: 'plan_my_day', title: 'Plan my day', status: 'live', setup: null, privacy: 'third_party_account_cloud_model', changes: 'none' },
      ],
    };
    mockFetch({ '/api/onboarding/command-center': cloudConnectedData });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('Plan my day')).toBeTruthy());
    expect(screen.getByText('connected account · cloud model may receive context')).toBeTruthy();
  });

  it('say hello drives a real /chat turn and records the funnel step', async () => {
    const fn = mockFetch({
      '/api/onboarding/command-center': WARM,
      '/chat': { reply: 'Hello sir, all systems nominal.' },
      '/api/onboarding/funnel': { ok: true, recorded: 'funnel.test_chat.complete' },
    });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('run')).toBeTruthy());
    fireEvent.click(screen.getByText('run'));
    await waitFor(() => expect(screen.getByText(/all systems nominal/)).toBeTruthy());
    const posts = fn.mock.calls.filter((c) => c[1] && c[1].method === 'POST').map((c) => String(c[0]));
    expect(posts.some((u) => u.includes('/chat'))).toBe(true);
    expect(posts.some((u) => u.includes('/api/onboarding/funnel'))).toBe(true);
  });

  it('a degraded "say hello" reply does NOT tick the test_chat step (honest wizard)', async () => {
    // Real-world finding (2026-07-08 test-drive): a fresh install where the model
    // 400s/is-unreachable returns a degraded "⚠️ can't reach the model" reply.
    // The panel used to record test_chat.complete anyway, so the wizard ticked
    // "Say hello ✓" on a hello that never actually reached a model.
    const fn = mockFetch({
      '/api/onboarding/command-center': WARM,
      '/chat': { reply: '⚠️ The local LM Studio model hit an error and couldn\'t answer.' },
      '/api/onboarding/funnel': { ok: true, recorded: 'funnel.test_chat.complete' },
    });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText('run')).toBeTruthy());
    fireEvent.click(screen.getByText('run'));
    await waitFor(() => expect(screen.getByText(/hit an error/)).toBeTruthy());  // shows the failure
    const posts = fn.mock.calls.filter((c) => c[1] && c[1].method === 'POST').map((c) => String(c[0]));
    expect(posts.some((u) => u.includes('/chat'))).toBe(true);                    // the hello was attempted
    const events = fn.mock.calls.filter((c) => String(c[0]).includes('/api/onboarding/funnel'))
      .map((c) => JSON.parse(c[1].body).event);
    expect(events).toEqual(['start']);                                            // but NOT recorded complete
  });

  it('cold start renders honestly (starting, no model, actions held)', async () => {
    mockFetch({
      '/api/onboarding/command-center': {
        install: { ready: false, version: '0.11.0', checks: {} },
        model: { backend: 'none', active_model: null, ready: null, cloud_configured: false },
        wizard: { steps: [], completed: [], complete: false, hint: null },
        first_actions: [
          { key: 'say_hello', title: 'Say hello', kind: 'chat', path: '/chat', ready: false, reason: 'still starting' },
          { key: 'morning_brief', title: 'Get your morning brief', kind: 'get', path: '/autonomy/brief', ready: false, reason: 'still starting' },
          { key: 'index_docs', title: 'Chat with a folder of your docs', kind: 'post', path: '/api/local-docs/index', ready: false, folders: [], reason: 'no folder configured — set local_docs.folders in Admin → settings' },
        ],
      },
    });
    render(<CommandCenterPanel />);
    await waitFor(() => expect(screen.getByText(/○ starting/)).toBeTruthy());
    expect(screen.queryByText('run')).toBeNull();
    expect(screen.getAllByText(/still starting/).length).toBeGreaterThan(0);
  });

  it('leads to the Channels page, where the bot is set up (H118)', async () => {
    const bot = { key: 'connect_telegram', title: 'Talk to Nerva from your phone (Telegram)', kind: 'page', path: '/v2/console/channels-config',
      ready: false, reason: 'no bot yet: set one up in Channels' };
    mockFetch({ '/api/onboarding/command-center': { ...WARM, first_actions: [...WARM.first_actions, bot] } });
    const aside = vi.fn();
    render(<CommandCenterPanel onOpenStep={aside} />);
    const link = await screen.findByRole('link', { name: 'open Channels' });
    expect(screen.getByText('no bot yet: set one up in Channels')).toBeTruthy();
    expect(link.getAttribute('href')).toMatch(/\/v2\/console\/channels-config$/);
    fireEvent.click(link);
    expect(aside).toHaveBeenCalled();
    expect(window.location.pathname).toMatch(/\/v2\/console\/channels-config$/);
    window.history.replaceState(null, '', '/');
  });
});

describe('the first yes (GAP-0) — one harmless action, both answers, then the result', () => {
  const ENTRY = { key: 'first_yes', title: 'Say yes to one harmless action', kind: 'decision', path: '/api/onboarding/first-yes',
    admin: true, ready: true, reason: null, state: 'offered' };
  const NOTHING = { state: 'unavailable', blocked: null, offer: null, job: null, run: null, running: false, audit: null, activation: null };
  const OFFERED = { ...NOTHING, state: 'offered',
    offer: { name: 'Morning brief', schedule_text: 'every day at 7:00', timezone: 'Europe/Bucharest', revision: 'rev-shown' } };
  const JOB = { id: 'abc', name: 'Morning brief', schedule_text: 'every day at 7:00', timezone: 'Europe/Bucharest', paused_reason: null };
  const DONE = { ...NOTHING, state: 'accepted', job: JOB,
    run: { id: 1, status: 'ok', at: '2026-12-25T08:00:00+00:00', text: 'Morning brief: nothing waits for you.', cut: false },
    audit: { seq: 3, action: 'job.suggestion.accepted', at: null, verified: true, reason: null },
    activation: { activated: true, seconds: 545, inferred_start: false } };

  /** A hub that holds one answer: `after` is what it says once it was answered. */
  function hub(after, { first = OFFERED, refuse = null } = {}) {
    let view = first;
    const posts = [];
    global.fetch = vi.fn().mockImplementation((url, opts) => {
      const reply = (body, status = 200) => Promise.resolve({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) });
      if (String(url).includes('/api/onboarding/command-center')) return reply({ ...WARM, first_actions: [ENTRY, ...WARM.first_actions] });
      if (!String(url).includes('/api/onboarding/first-yes')) return reply({});
      if (opts?.method === 'POST') {
        posts.push(JSON.parse(opts.body));
        if (refuse) return reply({ error: refuse }, 409);
        view = Array.isArray(after) ? after[0] : after;
        return reply(view);
      }
      const now = view;
      if (Array.isArray(after) && view !== first) view = after[1];
      return reply(now);
    });
    return posts;
  }

  it('shows what it proposes with both answers, and after a yes the result, its audit entry and the time it took', async () => {
    const posts = hub(DONE);
    render(<CommandCenterPanel />);
    const yes = await screen.findByRole('button', { name: 'Yes, run it now' });
    expect(screen.getByRole('button', { name: 'No, do not offer it again' })).toBeTruthy();
    const box = screen.getByRole('region', { name: 'Your first yes' });
    expect(box.textContent).toMatch(/Morning brief, once now and then every day at 7:00 \(Europe\/Bucharest\)/);
    expect(box.textContent).toMatch(/nothing is sent/);
    expect(posts).toEqual([]);
    fireEvent.click(yes); fireEvent.click(yes);
    expect(await screen.findByLabelText('Result')).toHaveProperty('textContent', 'Morning brief: nothing waits for you.');
    expect(posts).toEqual([{ decision: 'accept', revision: 'rev-shown' }]);     // the double click sent one
    expect(box.textContent).toMatch(/Audit log entry #3 · job\.suggestion\.accepted · signature checked/);
    expect(box.textContent).toMatch(/came 9 minutes after installation/);
    expect(screen.queryByRole('button', { name: 'Yes, run it now' })).toBeNull();
  });

  it('a no says that nothing was scheduled and takes both answers away', async () => {
    const posts = hub({ ...NOTHING, state: 'dismissed' });
    render(<CommandCenterPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'No, do not offer it again' }));
    expect(await screen.findByText(/You said no\. Nothing was scheduled\./)).toBeTruthy();
    expect(posts).toEqual([{ decision: 'dismiss' }]);
    expect(screen.queryByRole('button', { name: 'Yes, run it now' })).toBeNull();
    expect(screen.queryByLabelText('Result')).toBeNull();
  });

  it('waits for a run that has not finished and then shows it', async () => {
    hub([{ ...DONE, run: null, running: true }, DONE]);
    render(<CommandCenterPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Yes, run it now' }));
    expect(await screen.findByText(/first run is about to start/)).toBeTruthy();
    expect(await screen.findByLabelText('Result', {}, { timeout: 4000 })).toBeTruthy();
  });

  it('a refused yes shows the reason of the hub and still asks', async () => {
    hub(DONE, { refuse: 'The emergency stop is on, so no job runs. Lift it first. Nothing was scheduled.' });
    render(<CommandCenterPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Yes, run it now' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/emergency stop is on.*Nothing was scheduled/);
    expect(screen.getByRole('button', { name: 'Yes, run it now' })).toBeTruthy();
  });

  it('does not offer a yes that cannot run, and says why', async () => {
    hub(DONE, { first: { ...OFFERED, blocked: 'Nerva is in safe mode, where no job runs.' } });
    render(<CommandCenterPanel />);
    expect(await screen.findByText(/safe mode, where no job runs/)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Yes, run it now' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('says so when the run failed, the audit entry is missing or its check failed', async () => {
    hub(DONE, { first: { ...DONE, run: { ...DONE.run, status: 'failed', text: 'made-up failure' }, audit: null } });
    const one = render(<CommandCenterPanel />);
    expect(await screen.findByText(/Morning brief did not run \(failed\)/)).toBeTruthy();
    expect(screen.getByText('The audit log has no entry of a yes to this job.')).toBeTruthy();
    one.unmount();
    hub(DONE, { first: { ...DONE, audit: { ...DONE.audit, verified: false, reason: 'chain_broken:2' } } });
    render(<CommandCenterPanel />);
    expect(await screen.findByText(/the check failed \(chain_broken:2\)/)).toBeTruthy();
  });
});
