/* H634 — LOCAL MODELS measures a model on this computer, says what was found, and shows why the hub
   refuses an unsafe one. Only `fetch` is replaced. */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { LMStudioPanel } from '../gap';

const WHY = 'liar is not safe to choose: the server reports a context of 32,768 tokens, but dropped part of a prompt that fills it: 8,990 tokens really work. Free memory, or choose another model or window, and measure it again.';
const UNMEASURED = { verdict: 'unknown', code: 'not_measured', reason: 'It has not been measured on this computer', remedy: 'Measure it in Local Models, or run nerva model --measure' };
const MEASURED = {
  verdict: 'unsafe', code: 'context_not_usable', reason: 'the server reports a context of 32,768 tokens, but dropped part of it', remedy: 'Free memory',
  context: { reported: 32768, measured: 8990, result: 'cut' }, speed: { writes: 50, reads: 1000, clock: 'server' },
  memory: { file_bytes: 8 * 1024 ** 3, used_bytes: 9 * 1024 ** 3, gpu_bytes: 4.5 * 1024 ** 3 },
};

type Call = { method: string; url: string; body: any };
let calls: Call[] = [];
let fitness: any;
let run: any;

function reply(status: number, body: unknown) {
  return Promise.resolve({ ok: status < 400, status, headers: new Headers(), json: async () => body, text: async () => JSON.stringify(body) });
}

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  calls = []; fitness = UNMEASURED; run = null;
  globalThis.fetch = vi.fn((url: string, init?: RequestInit) => {
    const method = init?.method || 'GET';
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (url === '/api/models/local') return reply(200, { models: [{ id: 'liar', provider: 'ollama', available: true, configured: false,
      resident: false, controls: { can_configure: true }, fitness }] });
    if (url === '/api/models/local/switch') return reply(409, { error: 'local_model_unsafe', reason: 'context_not_usable', detail: WHY });
    if (url === '/api/models/local/measure') {
      if (method === 'POST') run = { provider: 'ollama', model: 'liar', status: 'running', step: 'speed', tokens: null, detail: '' };
      if (method === 'DELETE') run = { ...run, status: 'cancelled' };
      return reply(method === 'POST' ? 202 : 200, { run });
    }
    return reply(200, {});
  }) as unknown as typeof fetch;
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

const settle = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const press = async (el: HTMLElement) => { fireEvent.click(el); await settle(); };

describe('a local model is measured on this computer', () => {
  it('starts, follows and explains a measurement, then shows why the model is refused', async () => {
    render(<LMStudioPanel />);
    await settle();
    expect(screen.getByText('not measured')).toBeTruthy();
    await press(screen.getByRole('button', { name: 'measure' }));
    expect(calls.find((c) => c.method === 'POST')).toEqual({ method: 'POST', url: '/api/models/local/measure', body: { provider: 'ollama', model: 'liar' } });
    expect((screen.getByRole('button', { name: 'measure' }) as HTMLButtonElement).disabled).toBe(true);
    run = { ...run, step: 'context', tokens: 32768 };
    await settle(2000);
    expect(screen.getByTestId('measurement').textContent).toContain('filling 32,768 tokens of context');

    run = { ...run, status: 'done' }; fitness = MEASURED;
    await settle(2000);
    expect(screen.getByText('unsafe')).toBeTruthy();
    const facts = screen.getByTestId('fitness').textContent;
    expect(facts).toContain('Context that really works: 8,990 tokens of the 32,768 the server reports');
    expect(facts).toContain('Memory while loaded: 9 GiB, of which 1 GiB for the context');
    expect(facts).toContain('50% on the graphics card; the rest is in ordinary memory, which is slower');
    expect(facts).toContain('writes 50 tokens a second; an answer of 200 words takes about 5 s');
    const asked = calls.length;
    await settle(6000);
    expect(calls.length).toBe(asked);          // at rest: no polling

    await press(screen.getByRole('button', { name: 'set default' }));
    expect(screen.getByText(WHY)).toBeTruthy();
  });

  it('gives Stop back after one failed look at the hub', async () => {
    render(<LMStudioPanel />);
    await settle();
    await press(screen.getByRole('button', { name: 'measure' }));
    const hub = globalThis.fetch;
    globalThis.fetch = vi.fn(() => Promise.reject(new Error('offline'))) as unknown as typeof fetch;
    await settle(2000);
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
    globalThis.fetch = hub;
    await settle(2000);
    expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy();
  });

  it('stops a measurement and says that nothing was saved', async () => {
    render(<LMStudioPanel />);
    await settle();
    await press(screen.getByRole('button', { name: 'measure' }));
    await press(screen.getByRole('button', { name: 'Stop' }));
    expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/models/local/measure')).toBe(true);
    expect(screen.getByTestId('measurement').textContent).toContain('was stopped; nothing was saved');
    expect(screen.getByText('not measured')).toBeTruthy();
  });
});
