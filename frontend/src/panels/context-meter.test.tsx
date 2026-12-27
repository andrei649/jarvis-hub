// @ts-nocheck
/* CONTEXT METER panel (H412) — `fetch` is mocked so the real api client runs.
   Pins: the meter reads GET /sessions/{id}/context for the newest session; the bar's
   segments are the categories the hub answered (they add up to `used`); the compaction
   tier is the hub's own word; with no session the panel calls nothing and says so; the
   figures are labelled estimates, and an open panel asks nothing more while idle (D21). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { ContextMeterPanel } from './context-meter';

const METER = {
  session_id: 's-1', model: 'qwen2.5', window: 32000, used: 9000, free: 23000, percent: 28.1,
  categories: [
    { name: 'system', tokens: 2000, share: 0.0625 },
    { name: 'tools', tokens: 3000, share: 0.0938 },
    { name: 'skills', tokens: 500, share: 0.0156 },
    { name: 'memory', tokens: 500, share: 0.0156 },
    { name: 'history', tokens: 2500, share: 0.0781, turns: 12 },
    { name: 'attachments', tokens: 500, share: 0.0156, images: 0, attached_blocks: 1 },
  ],
  thresholds: { soft: 19200, hard: 27200, soft_ratio: 0.6, hard_ratio: 0.85 },
  compaction_tier: 'none', grid: [], measured: 8800, estimated: true, note: 'Estimates.',
};

function mockRoutes(map) {
  const fn = vi.fn(async (url) => {
    const res = map[String(url)];
    if (!res) throw new Error('unexpected fetch ' + url);
    return { ok: true, status: 200, json: async () => res };
  });
  global.fetch = fn;
  return fn;
}

beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => { vi.useRealTimers(); });

describe('ContextMeterPanel', () => {
  it("reads the newest session's meter and draws every category", async () => {
    const fn = mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': METER });
    render(<ContextMeterPanel />);
    await waitFor(() => expect(screen.getByText(/9,000 of 32,000 tokens/)).toBeTruthy());
    expect(fn.mock.calls.some((c) => String(c[0]) === '/sessions/s-1/context')).toBe(true);
    const segments = Array.from(document.querySelectorAll('[data-cat]'));
    expect(segments.map((s) => s.getAttribute('data-cat'))).toEqual(
      ['system', 'tools', 'skills', 'memory', 'history', 'attachments']);
    const total = METER.categories.reduce((n, c) => n + c.tokens, 0);
    expect(total).toBe(METER.used);
    expect(screen.getByTestId('tier').textContent).toMatch(/none/);
    expect(screen.getByText(/measured the last request at 8,800/)).toBeTruthy();
  });

  it("says how far off the estimate was, in the hub's words (H048)", async () => {
    const lines = ['Last request compared: Nerva estimated 9,100 tokens and lm-studio counted 10,240 for the same request (+12.5%).',
      "Over the last 14 requests to lm-studio qwen2.5, its provider's count was +8% to +15% against Nerva's estimate (median +12%). Scaled by that, the context above is 9,720 to 10,350 tokens."];
    mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': { ...METER, comparison: { last: null, model: null, likely: null, error: null, lines } } });
    render(<ContextMeterPanel />);
    const said = await screen.findByTestId('comparison');
    expect(Array.from(said.children).map((line) => line.textContent)).toEqual(lines);
  });

  it('marks a size the provider did not report as estimated, and only that', async () => {
    const show = async (capacity) => {
      mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': { ...METER, capacity } });
      const view = render(<ContextMeterPanel />);
      const text = (await screen.findByTestId('capacity')).textContent;
      view.unmount();
      return text;
    };
    expect(await show({ tokens: 32000, source: 'default', estimated: true,
      words: 'estimated: the provider did not report a limit; this is a small default' })).toBe(
      'The model reads 32,000 tokens at once estimated the provider did not report a limit; this is a small default');
    expect(await show({ tokens: 131072, source: 'provider', estimated: false, words: 'given by the provider' })).toBe(
      'The model reads 131,072 tokens at once  given by the provider');
  });

  it('names the engine in use and what it does with the older messages', async () => {
    const matching = { name: 'matching', does: 'stay only where they share words with your message', on: true };
    const show = async (meter) => {
      mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': meter });
      const view = render(<ContextMeterPanel />);
      const text = (await screen.findByTestId('engine')).textContent;
      const tier = screen.getByTestId('tier').textContent;
      view.unmount();
      return [text, tier];
    };
    const [text, tier] = await show({ ...METER, compaction_tier: 'summarize', engine: matching });
    expect(text).toBe('Context engine matching older messages stay only where they share words with your message');
    expect(tier).toMatch(/above the hard tier — older messages stay only where/);
    const [off] = await show({ ...METER, engine: { ...matching, on: false } });
    expect(off).toMatch(/waits: Compress long context is off/);
  });

  it('says what the last compaction did, and when its record is not the one that was written', async () => {
    const last = { at: 1766580000, verified: true, method: 'digest', fallback: 'failed',
      words: '12 older messages replaced by the fixed digest; the summary model failed; recorded in the audit log (1a2b3c4d5e6f).' };
    const show = async (last_compaction) => {
      mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': { ...METER, last_compaction } });
      const view = render(<ContextMeterPanel />);
      await screen.findByTestId('tier');
      const text = screen.queryByTestId('last-compaction')?.textContent ?? null;
      view.unmount();
      return text;
    };
    expect(await show(last)).toMatch(/^Last compaction .*\d.*: 12 older messages replaced by the fixed digest; the summary model failed; recorded/);
    expect(await show(last)).not.toMatch(/not verified/);
    expect(await show({ ...last, verified: false })).toMatch(/not verified$/);
    expect(await show(null)).toBeNull();
  });

  it('says what the last request still had of the conversation and why it was read anew, in the hub\'s words', async () => {
    const lines = ['Earlier details: 9 of 14 names, numbers, dates, files and links said here were in the last request.',
      'Prompt reuse: about 40 of 2,000 tokens began like the request before. The list of tools changed.'];
    const show = async (quality) => {
      mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': { ...METER, quality } });
      const view = render(<ContextMeterPanel />);
      await screen.findByTestId('tier');
      const rows = Array.from(screen.queryByTestId('quality')?.children ?? []).map((row) => row.textContent);
      view.unmount();
      return rows;
    };
    expect(await show({ lines })).toEqual(lines);
    expect(await show(null)).toEqual([]);
  });

  it('labels the figures as estimates and sends nothing more while the conversation is idle', async () => {
    vi.useFakeTimers();
    const hub = { ...METER, note: "Estimates from the runtime's own token estimator." };
    const fn = mockRoutes({ '/sessions': { sessions: [{ session_id: 's-1' }] }, '/sessions/s-1/context': hub });
    render(<ContextMeterPanel />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText(/· estimates$/)).toBeTruthy();
    expect(screen.getByText(hub.note)).toBeTruthy();
    // The estimate and the provider's own count stand side by side.
    expect(screen.getByText(/9,000 of 32,000 tokens/)).toBeTruthy();
    expect(screen.getByText(/The provider measured the last request at 8,800 tokens/)).toBeTruthy();
    const asked = () => fn.mock.calls.map((c) => String(c[0]));
    expect(asked()).toEqual(['/sessions', '/sessions/s-1/context']);
    await act(async () => { await vi.advanceTimersByTimeAsync(60 * 60 * 1000); });
    expect(asked()).toEqual(['/sessions', '/sessions/s-1/context']);
  });

  it('with no conversation calls no meter and says so', async () => {
    const fn = mockRoutes({ '/sessions': { sessions: [] } });
    render(<ContextMeterPanel />);
    await waitFor(() => expect(screen.getByText('No conversation to measure yet.')).toBeTruthy());
    expect(fn.mock.calls.every((c) => !String(c[0]).includes('/context'))).toBe(true);
  });
});
