// @ts-nocheck
/* QUICKBAR panel — `fetch` is mocked (not api/client) so the REAL client path runs.

   A command bar is the most tempting place in a product to put a shortcut past the
   rules, so every claim pinned here is about the panel refusing to be one:

   · the plan is rendered and NOT acted on — no navigation, no send;
   · `unresolved` gets its own state with the backend's reason verbatim, and it is
     never green: a bar that did not understand you has not succeeded at anything;
   · a query's route_hint is labelled a GUESS, because routing is decided on submit;
   · recall lives in localStorage and is never sent anywhere;
   · a browser that blocks storage leaves the bar working rather than throwing. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { onComposerLine } from '../composer-line';
import { QuickbarPanel, describePlan, readHistory, pushHistory } from './quickbar';

import { readWorkshopImport, clearWorkshopImport } from '../workshop-import';

const HELP = {
  ok: true,
  commands: [
    { command: '/memory', does: 'go to memory' },
    { command: '@<agent>: …', does: 'summon one of friday, athena…' },
  ],
  agents: ['friday', 'athena'],
  modes: ['memory', 'cockpit'],
  tabs: ['conversation'],
};

const ok = (payload) => ({ ok: true, status: 200, json: async () => payload });
const refuse = (status, payload) => ({ ok: false, status, json: async () => payload });

function mockFetch(routes) {
  const fn = vi.fn().mockImplementation((url) => {
    const hit = Object.entries(routes).find(([p]) => String(url).includes(p));
    return Promise.resolve(hit ? hit[1] : ok({}));
  });
  global.fetch = fn;
  return fn;
}

beforeEach(() => { try { localStorage.clear(); } catch { /* ignore */ } });

describe('QuickbarPanel — a preview, never an execution', () => {
  it('renders a resolved plan and does not act on it', async () => {
    const fetchMock = mockFetch({
      '/api/quickbar/resolve': ok({ ok: true, plan: { kind: 'navigate', mode: 'memory', input: '/memory' } }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '/memory' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText('would go to memory')).toBeTruthy());
    // Only read-only catalogs and the existing preview resolver — nothing executed.
    const called = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(called.every((u) => u.includes('/api/quickbar/') || u.endsWith('/api/commands'))).toBe(true);
  });

  it('says a summon WOULD ask, rather than asking', async () => {
    mockFetch({
      '/api/quickbar/resolve': ok({
        ok: true,
        plan: { kind: 'summon', agent: 'friday', text: 'what is on my calendar', input: '@friday …' },
      }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '@friday hi' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() =>
      expect(screen.getByText('would ask friday: what is on my calendar')).toBeTruthy());
  });

  const ask = async (plan, line) => {
    const fetchMock = mockFetch({ '/api/quickbar/resolve': ok({ ok: true, plan }), '/api/quickbar/help': ok(HELP) });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: line } });
    fireEvent.keyDown(screen.getByLabelText('quickbar line'), { key: 'Enter' });
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => String(c[0]).includes('/api/quickbar/resolve'))).toBe(true));
    return fetchMock;
  };
  const SESSIONS = { kind: 'command', name: 'sessions', command: '/sessions', line: '/sessions last', description: 'the recent sessions', usage: '', tier: 'user' };

  it('offers the choices of a mistyped command, and puts the chosen one in the message box unsent', async () => {
    const lines = [];
    const off = onComposerLine((line) => { lines.push(line); return true; });
    const fetchMock = await ask({ kind: 'unresolved', reason: 'unknown command /sesion', input: '/sesion last',
      choices: [SESSIONS, { kind: 'navigate', mode: 'memory', command: 'open memory', description: 'go to memory' }] }, '/sesion last');
    fireEvent.click(await screen.findByRole('button', { name: 'Put /sessions last in the message box' }));
    off();
    expect(lines).toEqual(['/sessions last']);
    expect(screen.getByRole('button', { name: 'open memory' })).toBeTruthy();
    expect(screen.queryByText(/already holds a draft/)).toBeNull();
    expect(fetchMock.mock.calls.map((c) => String(c[0])).filter((u) => /chat/.test(u))).toEqual([]);
    expect(readHistory()).toEqual([]);       // it named nothing yet
  });

  it('picks neither meaning of a name that is a page and a command', async () => {
    await ask({ kind: 'ambiguous', reason: '/memory has more than one meaning', input: '/memory', choices: [
      { ...SESSIONS, name: 'memory', command: '/memory', line: '/memory' },
      { kind: 'navigate', mode: 'memory', command: 'open memory', description: 'go to memory' }] }, '/memory');
    const at = window.location.pathname;
    expect(await screen.findByText('/memory has more than one meaning — choose one')).toBeTruthy();
    expect(window.location.pathname).toBe(at);
    fireEvent.click(screen.getByRole('button', { name: 'open memory' }));
    expect(window.location.pathname).toBe('/v2/memory');
  });

  it('says so when the message box already holds a draft', async () => {
    await ask({ ...SESSIONS, input: '/sessions last' }, '/sessions last');
    expect(await screen.findByText('would run /sessions in chat — the recent sessions')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Put /sessions last in the message box' }));     // nobody takes it
    expect(screen.getByText(/already holds a draft/)).toBeTruthy();
  });

  it('asks as the same person, about the same recipient, as the chat', async () => {
    localStorage.setItem('hud.admin_token', 'existing-owner-token');
    sessionStorage.setItem('nerva.chat.recipient', JSON.stringify({ agent: 'friday' }));
    const fetchMock = await ask({ kind: 'empty', input: '' }, '/brif');
    const [, sent] = fetchMock.mock.calls.find((c) => String(c[0]).includes('/api/quickbar/resolve'));
    expect(JSON.parse(sent.body)).toEqual({ text: '/brif', agent: 'friday' });
    expect(sent.headers['X-Admin-Token']).toBe('existing-owner-token');
    sessionStorage.clear();
  });

  it('gives an unresolved line its own state with the backend reason', async () => {
    mockFetch({
      '/api/quickbar/resolve': ok({
        ok: true, plan: { kind: 'unresolved', reason: 'unknown command /nope', input: '/nope' },
      }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '/nope' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText('unknown command /nope')).toBeTruthy());
    expect(screen.getByText('unresolved')).toBeTruthy();
  });

  it('labels a routing hint as a guess', async () => {
    mockFetch({
      '/api/quickbar/resolve': ok({
        ok: true, plan: { kind: 'query', route_hint: 'athena', input: 'what is the weather' },
      }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: 'weather' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText(/is a/)).toBeTruthy());
    expect(screen.getByText(/routing is decided when you actually send it/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'open in workshop' }));
    const draft = readWorkshopImport();
    expect(draft).toMatchObject({ kind: 'note', content: 'what is the weather' });
    clearWorkshopImport(draft.id);
  });

  it('surfaces a refusal instead of reading as success', async () => {
    mockFetch({
      '/api/quickbar/resolve': refuse(401, { reason: 'user token required' }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '/memory' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText(/refused · user token required/)).toBeTruthy());
  });

  it('keeps recall in this browser and never sends it anywhere', async () => {
    const fetchMock = mockFetch({
      '/api/quickbar/resolve': ok({ ok: true, plan: { kind: 'navigate', mode: 'memory', input: '/memory' } }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '/memory' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText('RECENT (this browser only)')).toBeTruthy());
    expect(readHistory()).toContain('/memory');
    // no request body ever carried the history
    const bodies = fetchMock.mock.calls.map((c) => String((c[1] && c[1].body) || ''));
    expect(bodies.every((b) => !b.includes('history'))).toBe(true);
  });

  it('does not recall a line that resolved to nothing actionable', async () => {
    mockFetch({
      '/api/quickbar/resolve': ok({ ok: true, plan: { kind: 'help', commands: [], input: '/help' } }),
      '/api/quickbar/help': ok(HELP),
    });
    render(<QuickbarPanel />);
    fireEvent.change(screen.getByLabelText('quickbar line'), { target: { value: '/help' } });
    fireEvent.click(screen.getByTitle('resolve this line'));
    await waitFor(() => expect(screen.getByText('the command menu')).toBeTruthy());
    expect(readHistory()).toEqual([]);
  });

  it('renders the command menu the backend grounded', async () => {
    mockFetch({ '/api/quickbar/help': ok(HELP) });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('/memory')).toBeTruthy());
    expect(screen.getByText('go to memory')).toBeTruthy();
  });

  it('lists the live chat commands with usage and owner tier without invoking one', async () => {
    localStorage.setItem('hud.admin_token', 'existing-owner-token');
    const fetchMock = mockFetch({
      '/api/quickbar/help': ok(HELP),
      '/api/commands': ok({ ok: true, commands: [
        { name: 'status', command: '/status', description: 'Hub status', tier: 'user', usage: '' },
        { name: 'stop', command: '/stop', description: 'Emergency stop', tier: 'admin', usage: '[reason]' },
      ] }),
    });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('/status')).toBeTruthy());
    expect(screen.getByText('/stop [reason]')).toBeTruthy();
    expect(screen.getByText('owner')).toBeTruthy();
    expect(screen.getByText('Emergency stop')).toBeTruthy();
    expect(screen.getByText(/Send a command in chat/)).toBeTruthy();
    expect(fetchMock.mock.calls.every(([, opts]) => !opts?.method || opts.method === 'GET')).toBe(true);
    const catalogCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/api/commands'));
    expect(catalogCall[1].headers['X-Admin-Token']).toBe('existing-owner-token');
    expect(screen.queryByRole('button', { name: /stop/ })).toBeNull();
    expect(readHistory()).toEqual([]);
  });

  it('renders typed owner shortcuts and partial catalog hints without acting on a choice', async () => {
    const fetchMock = mockFetch({
      '/api/quickbar/help': ok(HELP),
      '/api/commands': ok({ ok: true, commands: [], shortcuts: [
        { kind: 'quick', name: 'backup', command: '/backup', description: 'Run backup', usage: '', tier: 'admin' },
        { kind: 'skill', name: 'web-research', command: '/web-research', description: 'Research the web', usage: '', tier: 'admin' },
        { kind: 'bundle', name: 'daily-brief', command: '/bundle daily-brief', description: 'Load daily brief', usage: '', tier: 'admin' },
      ], truncated: true, shortcuts_unavailable: true }),
    });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('/bundle daily-brief')).toBeTruthy());
    expect(screen.getByText('quick')).toBeTruthy();
    expect(screen.getByText('skill')).toBeTruthy();
    expect(screen.getByText('bundle')).toBeTruthy();
    expect(screen.getByText(/catalog is truncated/i)).toBeTruthy();
    expect(screen.getByText(/some shortcuts are unavailable/i)).toBeTruthy();
    expect(screen.queryByText('No chat commands available for this session.')).toBeNull();
    expect(fetchMock.mock.calls.every(([, opts]) => !opts?.method || opts.method === 'GET')).toBe(true);
  });

  it('does not invent owner commands absent from the returned catalog', async () => {
    mockFetch({ '/api/quickbar/help': ok(HELP), '/api/commands': ok({ ok: true, commands: [
      { name: 'status', command: '/status', description: 'Hub status', tier: 'user', usage: '' },
    ] }) });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('/status')).toBeTruthy());
    expect(screen.queryByText('/stop')).toBeNull();
    expect(screen.queryByText('owner')).toBeNull();
  });

  it('shows catalog unavailability while keeping the existing quickbar menu usable', async () => {
    mockFetch({ '/api/quickbar/help': ok(HELP),
      '/api/commands': refuse(503, { reason: 'commands_unavailable' }) });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('Chat commands unavailable.')).toBeTruthy());
    expect(screen.getByText('/memory')).toBeTruthy();
    expect(screen.queryByText('/status')).toBeNull();
    expect(screen.getByTitle('resolve this line')).toBeTruthy();
  });

  it('distinguishes a live empty command registry from an unavailable one', async () => {
    mockFetch({ '/api/quickbar/help': ok(HELP), '/api/commands': ok({ ok: true, commands: [] }) });
    render(<QuickbarPanel />);
    await waitFor(() => expect(screen.getByText('No chat commands available for this session.')).toBeTruthy());
    expect(screen.queryByText('Chat commands unavailable.')).toBeNull();
  });

  /* ── the pure helpers ─────────────────────────────────────────────── */

  it('describes every plan kind without inventing an outcome', () => {
    expect(describePlan({ kind: 'navigate', tab: 'artifacts' })).toBe('would go to artifacts');
    expect(describePlan({ kind: 'summon', agent: 'friday' })).toBe('would ask friday');
    expect(describePlan({ kind: 'query' })).toBe('would ask — no routing guess');
    expect(describePlan({ kind: 'empty' })).toBe('nothing typed');
    expect(describePlan({ kind: 'unresolved', reason: 'nope' })).toBe('nope');
    expect(describePlan(null)).toBe('—');
  });

  it('bounds recall and moves a repeat to the front rather than duplicating it', () => {
    for (let i = 0; i < 30; i += 1) pushHistory(`line ${i}`);
    expect(readHistory().length).toBeLessThanOrEqual(20);
    pushHistory('line 5');
    expect(readHistory()[0]).toBe('line 5');
    expect(readHistory().filter((x) => x === 'line 5').length).toBe(1);
  });

  it('keeps working when the browser blocks storage', () => {
    const original = Object.getOwnPropertyDescriptor(window, 'localStorage');
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      get() { throw new Error('blocked'); },
    });
    try {
      expect(readHistory()).toEqual([]);
      expect(() => pushHistory('x')).not.toThrow();
    } finally {
      if (original) Object.defineProperty(window, 'localStorage', original);
    }
  });
});
