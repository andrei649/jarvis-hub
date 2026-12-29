// @ts-nocheck
/* O26-P3.1 — the six design-preview modes must have honest live gates.
   Finance in particular must not flip LIVE from the balance plugin's realistic
   mock payload (`mock:true`); that stays SEED until real owner data is wired. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MODE_LIVE_KEYS } from '../app';
import { balancePayloadIsLive, pluginIsConfigured, useLiveModes } from '../api/live';
import { ModePage } from '../frame/ModePage';
import { pageForRoute } from '../nav/routes';
import { FinanceMode, HealthMode } from '../modes4';
import { CommsMode } from '../modes3';
import { V2 } from '../data';
import { liveSourceState } from '../LiveSourceChip';
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';

describe('preview mode live-key coverage', () => {
  it('covers all six P3.1 preview modes', () => {
    for (const mode of ['build', 'comms', 'finance', 'health', 'knowledge', 'family']) {
      expect(MODE_LIVE_KEYS[mode]).toEqual([mode.toUpperCase()]);
      expect(liveSourceState(mode, false, { [mode.toUpperCase()]: true }, MODE_LIVE_KEYS)).toBe('live');
    }
  });
});

describe('preview mode plugin honesty helpers', () => {
  it('does not treat enabled-but-unconfigured plugins as configured', () => {
    expect(pluginIsConfigured({ id: 'balance', enabled: true, configured: false })).toBe(false);
    expect(pluginIsConfigured({ id: 'balance', enabled: false, configured: true })).toBe(false);
    expect(pluginIsConfigured({ id: 'balance', enabled: true, configured: true })).toBe(true);
  });

  it('keeps balance mock payloads out of LIVE finance', () => {
    expect(balancePayloadIsLive({ mock: true, ing: [{ balance: 100 }] })).toBe(false);
    expect(balancePayloadIsLive({ mock: false, csv: [{ balance: 100 }] })).toBe(true);
  });
});

describe('Finance preview honesty', () => {
  it('does not render the seeded sweep banner when live finance has no pending items', () => {
    const original = V2.FINANCE;
    try {
      V2.FINANCE = { ...original, net_worth: '—', mom: 'owner data', accounts: [], budgets: [], watches: [], pending: [] };
      render(React.createElement(FinanceMode, { t: V2.I18N.en }));
      expect(screen.queryByText(/sweep awaiting approval/i)).toBeNull();
    } finally {
      V2.FINANCE = original;
    }
  });
});

describe('Comms preview honesty', () => {
  it('can render configured channels without seeded inbox threads', () => {
    const original = V2.COMMS;
    try {
      V2.COMMS = { ...original, threads: [], channels: [{ id: 'telegram', label: 'Telegram', count: 0 }] };
      render(React.createElement(CommsMode, { t: V2.I18N.en }));
      expect(screen.getByText(/no live comms threads/i)).toBeTruthy();
    } finally {
      V2.COMMS = original;
    }
  });
});

/* The Finance and Health pages over the hub's own answers: live only for what really answered,
   the hub's reason otherwise, and the demo figures never under a live label. */
describe('Finance and Health pages from the hub', () => {
  const seeds = { FINANCE: V2.FINANCE, HEALTH: V2.HEALTH };
  const realFetch = globalThis.fetch;
  let answers: Record<string, unknown>;
  beforeEach(() => {
    answers = {};
    globalThis.fetch = vi.fn((url: string) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, '');
      return Promise.resolve(path in answers
        ? new Response(JSON.stringify(answers[path]), { status: 200, headers: { 'Content-Type': 'application/json' } })
        : new Response('{}', { status: 404 }));
    }) as typeof fetch;
  });
  afterEach(() => { globalThis.fetch = realFetch; Object.assign(V2, seeds); V2.MODE_NOTES = {}; });

  let done = false;
  function Page({ mode }: any) {
    const { live } = useLiveModes();
    done = V2.MODE_NOTES.health !== undefined;
    const key = mode.toUpperCase();
    return React.createElement(ModePage, {
      mode, page: pageForRoute({ mode, panel: null }),
      lang: 'en', attention: {} as any, navigate: () => {}, onFind: () => {}, onDemo: () => {},
      demo: false, live, liveKeys: [key], emptyReason: V2.MODE_NOTES[mode],
    }, React.createElement(mode === 'finance' ? FinanceMode : HealthMode, { t: V2.I18N.en }));
  }
  const show = async (mode: string) => {
    done = false;
    render(React.createElement(Page, { mode }));
    await waitFor(() => expect(done).toBe(true));
  };
  const health = (row: object) => ({ plugins: [{ id: 'apple-health', enabled: true, ...row }] });

  it('lists the masked accounts and balances of a readable export', async () => {
    answers['/api/finance/accounts'] = { configured: true, read: true, reason: '', note: '',
      accounts: [{ source: 'csv', account: '…0000', balance: 12450.32, currency: 'RON' }] };
    await show('finance');
    expect(await screen.findByText('…0000')).toBeTruthy();
    expect(screen.getByText('12,450.32 RON')).toBeTruthy();
    expect(screen.queryByText('Savings ladder')).toBeNull();
    expect(screen.queryByText('€312,480')).toBeNull();
    expect(screen.getByText('Live')).toBeTruthy();
  });

  it('says why the export cannot be read, with no accounts and no live label', async () => {
    answers['/api/finance/accounts'] = { configured: true, read: false, reason: 'bal.csv has no "balance" column', note: '', accounts: [] };
    await show('finance');
    expect(await screen.findByText(/could not be read: bal\.csv has no "balance" column/)).toBeTruthy();
    expect(screen.queryByText('Savings ladder')).toBeNull();
    expect(screen.queryByText('Live')).toBeNull();
  });

  it('shows the reason beside what else is live', async () => {
    answers['/api/market/watchlist/saved'] = { watches: [{ symbol: 'AAPL', low: 1, high: 2 }] };
    answers['/api/finance/accounts'] = { configured: true, read: false, reason: 'the file bal.csv was not found', note: '', accounts: [] };
    await show('finance');
    expect(await screen.findByText('AAPL')).toBeTruthy();
    expect(screen.getByText(/the file bal\.csv was not found/)).toBeTruthy();
    expect(screen.queryByText('Savings ladder')).toBeNull();
  });

  it('does not call the health page live while the bridge is silent', async () => {
    answers['/plugins'] = health({ configured: true, degraded: true, degraded_reason: 'did not answer' });
    await show('health');
    expect(await screen.findByText(/Not connected: the Apple Health bridge did not answer/)).toBeTruthy();
    expect(screen.queryByText('Live')).toBeNull();
  });

  it('says no address is set, and never shows the sample rings', async () => {
    answers['/plugins'] = health({ configured: false, degraded: true });
    await show('health');
    expect(await screen.findByText(/no Apple Health bridge is set/)).toBeTruthy();
    expect(screen.queryByText('Resting HR')).toBeNull();
  });

  it('is live once the bridge answered, without the sample figures', async () => {
    answers['/plugins'] = health({ configured: true, degraded: false });
    await show('health');
    expect(await screen.findByText(/the LAN bridge answers/)).toBeTruthy();
    expect(screen.getByText('Live')).toBeTruthy();
    expect(screen.queryByText('Resting HR')).toBeNull();
  });
});
