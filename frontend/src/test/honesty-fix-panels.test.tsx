// @ts-nocheck
/* Regressions for the 2026-08-01 honesty fixes (test-manual ch04/ch10 findings):
   PNL-106 — A2A decide body is {approve}, not {approved} (422'd invisibly);
   dead-fallback — OAuth/auth-profile panels render the API's bare object maps;
   PNL-059 — a down KG store must not render as a clean empty graph;
   WFL-078/PNB-018 — EVAL compare reads the API's `regressed`/`improved` keys. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import gapSource from '../gap.tsx?raw';
import { A2AInboxPanel, AuthProfilesPanel, KgPanel, OAuthPanel } from '../gap';

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url) => {
    const hit = Object.entries(routes).find(([p]) => String(url).includes(p));
    return Promise.resolve({ ok: true, status: 200, json: async () => (hit ? hit[1] : {}) });
  });
  global.fetch = fn;
  return fn;
}

describe('A2AInboxPanel (PNL-106) — the only peer-task governance surface works', () => {
  it('POSTs {approve: true} to the decide endpoint', async () => {
    const fn = mockFetch({
      '/api/a2a/inbox': { inbox: [{ id: 't1', peer: 'peer-a', task: 'sync notes' }] },
    });
    render(<A2AInboxPanel />);
    await waitFor(() => expect(screen.getByText('peer-a')).toBeTruthy());
    fireEvent.click(screen.getAllByText('✓')[0]);
    await waitFor(() => {
      const post = fn.mock.calls.find((c) => String(c[0]).includes('/api/a2a/inbox/t1/decide') && c[1]?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body)).toEqual({ approve: true });
    });
  });
});

describe('OAuthPanel — bare {service: status} map renders (dead-fallback fix)', () => {
  it('shows each service with its connected state', async () => {
    mockFetch({
      '/api/oauth/status': {
        gmail: { connected: true, label: 'Gmail' },
        spotify: { connected: false, label: 'Spotify' },
      },
    });
    render(<OAuthPanel />);
    await waitFor(() => expect(screen.getByText('gmail')).toBeTruthy());
    expect(screen.getByText('spotify')).toBeTruthy();
    expect(screen.getByText('connected')).toBeTruthy();
    expect(screen.getByText('not connected')).toBeTruthy();
  });
});

describe('OAuthPanel — a sign-in is renewed as the owner, and a refusal is shown', () => {
  const GMAIL = { connected: true, configured: true, needs: [], label: 'Gmail' };
  const hub = (status, refresh) => {
    const asked = [];
    global.fetch = vi.fn().mockImplementation(async (url, init) => {
      if (!String(url).includes('/api/oauth/refresh')) return { ok: true, status: 200, json: async () => status() };
      asked.push({ url: String(url), headers: init.headers });
      const [code, body] = refresh;
      return { ok: code < 400, status: code, json: async () => body, text: async () => JSON.stringify(body) };
    });
    return asked;
  };

  it('sends the admin token and says the sign-in was renewed', async () => {
    localStorage.setItem('hud.admin_token', 'owner-token');
    const asked = hub(() => ({ gmail: GMAIL }), [200, { ok: true, service: 'gmail' }]);
    render(<OAuthPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'refresh gmail' }));
    await screen.findByText('gmail · renewed');
    expect(asked).toHaveLength(1);
    expect(asked[0].url).toContain('service=gmail');
    expect(asked[0].headers['X-Admin-Token']).toBe('owner-token');
  });

  it.each([
    [[401, { error: 'admin token required' }], 'admin token required'],
    [[200, { ok: false, error: 'Google did not renew the sign-in: disconnect, then connect again' }], 'Google did not renew'],
  ])('shows why when the hub answers %j', async (refresh, why) => {
    hub(() => ({ gmail: GMAIL }), refresh);
    render(<OAuthPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'refresh gmail' }));
    expect((await screen.findByRole('alert')).textContent).toContain(why);
  });

  it('names the missing setting instead of a connect button that cannot work', async () => {
    hub(() => ({ calendar: { connected: false, configured: false, needs: ['GOOGLE_CLIENT_ID'] } }), []);
    render(<OAuthPanel />);
    await screen.findByText('GOOGLE_CLIENT_ID');
    expect(screen.queryByText('connect')).toBeNull();
  });

  it('begins a new sign-in at each press of connect', async () => {
    let n = 0;
    global.fetch = vi.fn(async (url) => ({ ok: true, status: 200, json: async () => (String(url) === '/api/oauth/calendar/connect'
      ? { url: `http://127.0.0.1:8080/api/oauth/start?ticket=${n += 1}`, id: `f${n}`, binding: 'b', returns_here: true, provider: 'Google' }
      : { calendar: { connected: false, configured: true, needs: [], missing_permission: true, sign_in: n === 1 ? { id: 'f1', state: 'failed', said: 'Token exchange failed' } : null } }) }));
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    render(<OAuthPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'connect calendar' }));
    expect(await screen.findByText(/Token exchange failed/)).toBeTruthy();
    expect(screen.getByText('no permission')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'connect calendar' }));
    await waitFor(() => expect(open).toHaveBeenLastCalledWith('http://127.0.0.1:8080/api/oauth/start?ticket=2', '_blank', 'noopener'));
  });
});

describe('AuthProfilesPanel — {pools: {provider: status}} renders (dead-fallback fix)', () => {
  it('lists each provider pool', async () => {
    mockFetch({
      '/api/llm/auth-profiles': { pools: { anthropic: { keys: 2, healthy: true }, gemini: { keys: 1, healthy: false } } },
    });
    render(<AuthProfilesPanel />);
    await waitFor(() => expect(screen.getByText('anthropic')).toBeTruthy());
    expect(screen.getByText('gemini')).toBeTruthy();
  });
});

describe('KgPanel (PNL-059) — a down store is not a clean empty graph', () => {
  it('surfaces the 200-with-error body instead of rendering silence', async () => {
    mockFetch({
      '/api/kg/entities': { entities: [], stats: {}, error: 'entity store not available' },
    });
    render(<KgPanel />);
    await waitFor(() => expect(screen.getByText(/entity store not available/)).toBeTruthy());
  });
});

describe('EvalPanel compare keys (WFL-078/PNB-018) — source-level pin', () => {
  it('reads regressed/improved (the API keys), not regressions/improvements', () => {
    expect(gapSource).toMatch(/cmp\.regressed/);
    expect(gapSource).toMatch(/cmp\.improved/);
    expect(gapSource).not.toMatch(/cmp\.regressions/);
    expect(gapSource).not.toMatch(/cmp\.improvements/);
  });
});
