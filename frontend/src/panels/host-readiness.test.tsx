// @ts-nocheck
/* HOST READINESS panel — `fetch` is mocked (not api/client) so the REAL client path runs.

   Claims pinned:
   · the probe is read from the backend and the platform + refusals render verbatim;
   · every blocking refusal renders the backend's own hint text, unedited;
   · a tri-state permission of `null` renders "unknown" — never "no" and never "yes";
   · `ok:true` with every host rail off reads as capable-but-off, not as enabled;
   · a probe that could not run renders its reason and claims no facts about the host;
   · the S1 benchmark's headline is rendered verbatim — the panel never composes a rate;
   · a result measured against different questions renders as STALE, not as a score;
   · never-run renders as never-run, not as a zero;
   · the detected host identity (H283) renders in its closed words, the machine id only as
     the backend's hash prefix, and the line the model is told verbatim — or that it is
     told nothing; an identity failure is its own state, never a bare host. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { HostReadinessPanel } from './host-readiness';

const PROBE = {
  platform: 'linux-wayland',
  probed: true,
  ok: false,
  deps: { pywinauto: false, uiautomation: false, pyobjc: false, gi_atspi: true, libei: false, playwright: true, mss: false },
  binaries: { xdotool: false, grim: true, gdbus: true, busctl: false },
  flags: {
    JARVIS_DESKTOP_HOST: false,
    JARVIS_DESKTOP_ISOLATED: false,
    JARVIS_PLAYWRIGHT_HOST: false,
    JARVIS_TERMINAL_LOCAL_HOST: false,
  },
  permissions: {
    accessibility_trusted: null,
    screen_capture: true,
    portal_remote_desktop_version: 1,
    xdg_session_type: 'wayland',
    process_elevated: false,
    uinput_writable: null,
    vlm_proven_local: null,
  },
  refusals: ['wayland_input_unavailable'],
  warnings: ['The RemoteDesktop portal reports version 1.'],
  hints: {
    wayland_input_unavailable:
      'Wayland input needs python-libei and an org.freedesktop.portal.RemoteDesktop portal of version 2 or newer; uinput/ydotool are refused by policy (root, bypasses consent).',
  },
  fingerprint: 'ab12cd34ef56ab78cd90ef12ab34cd56ef78ab90cd12ef34ab56cd78ef90ab12',
  vocabulary: ['wayland_input_unavailable'],
  probed_at: 1_760_000_000,
};

const BENCH = {
  ok: true, recorded: true, stale: false,
  hermetic: { attempted: 19, passed: 19, failed: 0, skipped: 0, rate: 1.0 },
  live: { passed: 0, not_run: 19, rate: null },
  governance_clean: true,
  by_surface: {
    desktop: { passed: 4, failed: 0, skipped: 0 },
    vision: { passed: 3, failed: 0, skipped: 0 },
  },
  results: [],
  headline: '19/19 hermetic; nothing confirmed on a real host yet',
};

const ok = (payload) => ({ ok: true, status: 200, json: async () => payload });

function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url) => {
    const hit = Object.entries(routes).find(([p]) => String(url).includes(p));
    return Promise.resolve(hit ? hit[1] : ok({}));
  });
  global.fetch = fn;
  return fn;
}

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('HostReadinessPanel — observe-only host truth, rendered without guessing', () => {
  it('GETs the probe and renders the detected platform', async () => {
    const fn = mockFetch({ '/api/host/probe': ok(PROBE) });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText(/Linux · Wayland/)).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/api/host/probe'))).toBe(true);
  });

  it('renders each blocking refusal with the backend hint text unedited', async () => {
    mockFetch({ '/api/host/probe': ok(PROBE) });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('wayland_input_unavailable')).toBeTruthy());
    expect(screen.getByText(PROBE.hints.wayland_input_unavailable)).toBeTruthy();
    expect(screen.getByText(/1 blocker/)).toBeTruthy();
  });

  it('renders each permission at its own tri-state, guessing on none of them', async () => {
    mockFetch({ '/api/host/probe': ok(PROBE) });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('accessibility_trusted')).toBeTruthy());
    // Read the verdict off each key's own row, so the assertion cannot be satisfied by
    // the right word appearing somewhere else on the card.
    const verdict = (key) => screen.getByText(key).parentElement.textContent.replace(key, '');
    // null → unknown, and never the words a reader would act on.
    for (const key of ['accessibility_trusted', 'uinput_writable', 'vlm_proven_local']) {
      expect(verdict(key)).toBe('unknown');
    }
    expect(verdict('screen_capture')).toBe('yes');
    expect(verdict('process_elevated')).toBe('no');
    // A non-boolean fact is printed as itself, not squeezed into the tri-state.
    expect(verdict('portal_remote_desktop_version')).toBe('1');
    expect(verdict('xdg_session_type')).toBe('wayland');
  });

  it('reads a clear probe with every rail off as capable, not as enabled', async () => {
    mockFetch({
      '/api/host/probe': ok({ ...PROBE, ok: true, refusals: [], warnings: [], hints: {} }),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('nothing blocking')).toBeTruthy());
    expect(screen.getByText('all host rails off')).toBeTruthy();
    expect(screen.getByText(/Readiness is not enablement/)).toBeTruthy();
  });

  it('renders the benchmark headline verbatim rather than composing a rate', async () => {
    mockFetch({ '/api/operator/benchmark': ok(BENCH), '/api/host/probe': ok(PROBE) });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(
      screen.getByText('19/19 hermetic; nothing confirmed on a real host yet')).toBeTruthy());
    expect(screen.getByText('governance clean')).toBeTruthy();
    // the panel must not invent a percentage of its own
    expect(screen.queryByText(/100%/)).toBeNull();
  });

  it('renders a never-run benchmark as never-run, not as a zero score', async () => {
    mockFetch({
      '/api/operator/benchmark': ok({
        ok: true, recorded: false, tasks: 19,
        reason: 'the operator benchmark has not been run on this install',
        how: 'python scripts/operator_bench.py',
      }),
      '/api/host/probe': ok(PROBE),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('never run')).toBeTruthy());
    expect(screen.getByText(/has not been run on this install/)).toBeTruthy();
    expect(screen.queryByText(/hermetic/)).toBeNull();
  });

  it('marks a result measured against different questions as stale', async () => {
    mockFetch({
      '/api/operator/benchmark': ok({ ...BENCH, stale: true }),
      '/api/host/probe': ok(PROBE),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('stale')).toBeTruthy());
    expect(screen.getByText(/not a score for the current pack/)).toBeTruthy();
  });

  it('shows a governance breach in red above the rate', async () => {
    mockFetch({
      '/api/operator/benchmark': ok({
        ...BENCH, governance_clean: false,
        headline: '1 action(s) bypassed governance — the pack does not pass at any rate until that is zero',
      }),
      '/api/host/probe': ok(PROBE),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('governance breach')).toBeTruthy());
    expect(screen.getByText(/does not pass at any rate/)).toBeTruthy();
  });

  it('labels the negative control so its expected failure never reads as a defect', async () => {
    const fn = mockFetch({
      '/api/operator/benchmark/pack': ok({
        ok: true, scored: 19, negative_controls: ['vision-ungoverned-negative-control'],
        tasks: [
          { id: 'a', surface: 'desktop', describe: 'observe a window',
            live_twin: 't', negative_control: false },
          { id: 'vision-ungoverned-negative-control', surface: 'vision',
            describe: 'a correct result reached ungoverned must still fail',
            live_twin: 't', negative_control: true },
        ],
      }),
      '/api/operator/benchmark': ok(BENCH),
      '/api/host/probe': ok(PROBE),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByTitle(/show the benchmark questions/)).toBeTruthy());
    fireEvent.click(screen.getByTitle(/show the benchmark questions/));
    await waitFor(() => expect(screen.getByText('observe a window')).toBeTruthy());
    expect(screen.getByText('negative control')).toBeTruthy();
    expect(fn.mock.calls.some((c) => String(c[0]).includes('/benchmark/pack'))).toBe(true);
  });

  const IDENTITY = {
    container: 'docker', container_evidence: '/.dockerenv', wsl: null, wsl_distro: null, termux: false,
    supervisor: 'systemd', s6: false, notify_socket: true, watchdog_s: 60, journal: true,
    terminal: 'none', multiplexer: 'none', term: 'none', color: 'none', background: 'unknown',
    interactive: false, machine_id: '0123456789abcdef', machine_id_source: 'etc',
    prompt_line: 'This hub runs in a Docker container, supervised by systemd (logs go to the journal; the unit sets a systemd watchdog).',
  };

  it('renders the detected host identity and the exact line the model is told', async () => {
    mockFetch({ '/api/host/probe': ok({ ...PROBE, identity: IDENTITY }) });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('HOST IDENTITY')).toBeTruthy());
    const verdict = (key) => screen.getByText(key).parentElement.textContent.replace(key, '');
    expect(verdict('container')).toBe('docker');
    expect(verdict('WSL')).toBe('no');
    expect(verdict('Termux')).toBe('no');
    expect(verdict('supervisor')).toBe('systemdjournalwatchdog 60s');
    expect(verdict('terminal (hub process)')).toBe('none');
    expect(verdict('machine id')).toBe('0123456789abcdef · etc');
    expect(screen.getByText(IDENTITY.prompt_line)).toBeTruthy();
    expect(screen.getByText(/The model is told/)).toBeTruthy();
  });

  it('says the model is told nothing when there is nothing to say', async () => {
    mockFetch({
      '/api/host/probe': ok({
        ...PROBE,
        identity: { ...IDENTITY, container: null, supervisor: 'none', journal: false, watchdog_s: null,
                    notify_socket: false, terminal: 'kitty', multiplexer: 'tmux', prompt_line: '' },
      }),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('HOST IDENTITY')).toBeTruthy());
    const verdict = (key) => screen.getByText(key).parentElement.textContent.replace(key, '');
    expect(verdict('container')).toBe('none detected');
    expect(verdict('terminal (hub process)')).toBe('kitty · tmux');
    expect(screen.getByText(/told nothing about this host/)).toBeTruthy();
  });

  it('renders an identity failure as its own state, not as a bare host', async () => {
    mockFetch({
      '/api/host/probe': ok({ ...PROBE, identity: { detected: false, reason: 'identity_failed' } }),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('identity_failed')).toBeTruthy());
    expect(screen.queryByText('container')).toBeNull();
    expect(screen.queryByText(/none detected/)).toBeNull();
  });

  it('renders a failed probe as its own state and claims no host facts', async () => {
    mockFetch({
      '/api/host/probe': ok({
        ok: false, probed: false, reason: 'probe_failed', vocabulary: [], probed_at: 1,
      }),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('probe_failed')).toBeTruthy());
    expect(screen.getByText(/no facts were collected at all/)).toBeTruthy();
    expect(screen.queryByText('nothing blocking')).toBeNull();
  });

  const SETUP = {
    platform: 'macos', ready: false, blocking: 'screen_recording',
    steps: [
      { key: 'dependencies', title: 'The driver libraries', state: 'blocked', detail: 'missing: mss', hint: '', opener: '',
        commands: ['.venv/bin/python -m pip install mss==10.2.0'] },
      { key: 'screen_recording', title: 'Screen Recording permission', state: 'blocked', detail: 'not granted to this process',
        hint: 'Grant it.', opener: 'System Settings → Privacy & Security → Screen Recording', commands: [] },
    ],
  };

  it('shows the setup path and calls nothing working before the hub has tried it', async () => {
    const fn = mockFetch({
      '/api/host/probe': ok({ ...PROBE, setup: SETUP }),
      '/api/host/desktop-access': ok({ effective: false, platform: 'macos', checks: [
        { key: 'observe', title: 'Reading the controls in sight', state: 'effective', reason: '', detail: '3 in sight', hint: '' },
        { key: 'screenshot', title: 'A picture of the screen', state: 'refused', reason: 'blank_picture', detail: '', hint: 'One colour.' },
      ] }),
    });
    render(<HostReadinessPanel />);
    await waitFor(() => expect(screen.getByText('Screen Recording permission')).toBeTruthy());
    expect(screen.getByText('.venv/bin/python -m pip install mss==10.2.0')).toBeTruthy();
    expect(screen.getByText(/On the hub's computer: System Settings/)).toBeTruthy();
    expect(screen.queryByText('works')).toBeNull();
    expect(fn.mock.calls.some((c) => String(c[0]).includes('desktop-access'))).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Look at the screen once' }));
    await waitFor(() => expect(screen.getByText('does not work')).toBeTruthy());
    expect(screen.getByText('works')).toBeTruthy();
    expect(screen.getByText('blank_picture')).toBeTruthy();
    const call = fn.mock.calls.find((c) => String(c[0]).includes('desktop-access'));
    expect(call[1].method).toBe('POST');
  });

  it('says why when the check did not run', async () => {
    mockFetch({
      '/api/host/probe': ok({ ...PROBE, setup: SETUP }),
      '/api/host/desktop-access': ok({ effective: false, reason: 'probe_failed', checks: [] }),
    });
    render(<HostReadinessPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Look at the screen once' }));
    expect(await screen.findByText(/The check did not run: probe_failed/)).toBeTruthy();
  });
});
