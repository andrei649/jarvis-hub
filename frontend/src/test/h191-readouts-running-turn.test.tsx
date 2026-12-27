import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';

configure({ asyncUtilTimeout: 4000 });   // the whole page is mounted

/* H191 — the readouts the owner chose change while a reply is still being written: the page, its
   stream client and the frames of POST /chat/stream are the real ones, the hub's answers are not. */
vi.mock('../voice', () => ({ useVoice: () => ({ active: false, toggle: () => {} }) }));
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));

let wire: ReadableStreamDefaultController<Uint8Array> | null = null;      // the newest reply
const frame = (payload: unknown, on = wire) => act(async () => { on!.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(payload)}\n\n`)); });
const progress = (tokens: number, prompt: number, on = wire) => frame({ type: 'outcome_progress', outcome: {
  output: { tokens, basis: 'visible_estimate' }, context_detail: { prompt_tokens: prompt, window_tokens: 10_000 } } }, on);

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('fetch', vi.fn(async (url: string) => String(url).endsWith('/chat/stream')
    ? new Response(new ReadableStream({ start: (controller) => { wire = controller; } }), { headers: { 'Content-Type': 'text/event-stream' } })
    : Response.json({ configured: false, revision: '0', preferences: {} })));
  localStorage.clear(); sessionStorage.clear();
  localStorage.setItem('hud.seen', '1');
  history.replaceState(null, '', '/v2/chat');
  wire = null;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const value = (name: string) => document.querySelector(`footer [data-readout-value="${name}"]`)?.textContent;
const choose = (name: string) => fireEvent.click(screen.getByRole('checkbox', { name }));

it('refreshes the chosen readouts while the reply is still running, and keeps the choice on the next page load', async () => {
  const first = render(<App />);
  await waitFor(() => expect(document.querySelector('[data-composer]')).toBeTruthy());
  fireEvent.click(screen.getByRole('button', { name: 'Readouts' }));
  choose('Running reply'); choose('Context used'); choose('This machine');
  expect(document.querySelector('footer [data-readout="reply"]')?.textContent).toContain('none running');

  fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: 'A long question' } });
  fireEvent.click(document.querySelector('[data-composer-send]')!);
  await waitFor(() => expect(wire).toBeTruthy());
  await frame({ type: 'start', agent: 'jarvis' });
  await frame({ type: 'token', text: 'Some words' });
  await progress(3, 1_000);
  await waitFor(() => expect(value('context')).toBe('10%'));
  expect(value('output')).toBe('~3 tokens');
  const elapsed = value('elapsed');
  await progress(9, 4_200);                                  // the model was asked again, with more
  await waitFor(() => expect(value('context')).toBe('42%'));
  expect(value('output')).toBe('~9 tokens');
  await waitFor(() => expect(value('elapsed')).not.toBe(elapsed));
  expect(document.querySelector('[data-working]')).toBeTruthy();                // all of this before its end
  expect(document.querySelector('footer [data-readout="machine"]')).toBeNull();

  await frame({ type: 'end', text: 'Some words', agent: 'jarvis', session_id: 'chat', session_instance: 'one',
    outcome: { context_detail: { prompt_tokens: 4_300, window_tokens: 10_000 } } });
  await waitFor(() => expect(value('elapsed')).toBeUndefined());
  expect(value('context')).toBe('43%');
  first.unmount();
  render(<App />);
  await waitFor(() => expect(document.querySelector('footer [data-readout="context"]')).toBeTruthy());
  expect(document.querySelector('footer [data-readout="machine"]')).toBeNull();
}, 20_000);

it('keeps following the reply that is being written when another message is sent behind it', async () => {
  localStorage.setItem('hud.readouts', '{"reply":true,"context":true}');
  render(<App />);
  await waitFor(() => expect(document.querySelector('[data-composer]')).toBeTruthy());
  const send = (text: string) => {
    fireEvent.change(document.querySelector('[data-composer]')!, { target: { value: text } });
    fireEvent.click(document.querySelector('[data-composer-send]')!);
  };
  send('A long question');
  await waitFor(() => expect(wire).toBeTruthy());
  const first = wire;
  await progress(3, 1_000);
  await waitFor(() => expect(value('context')).toBe('10%'));
  await new Promise((done) => setTimeout(done, 1_100));
  send('And another');                                       // it runs after the first
  await waitFor(() => expect(wire).not.toBe(first));
  await progress(9, 4_200, first);
  await waitFor(() => expect(value('context')).toBe('42%'));
  expect(value('output')).toBe('~9 tokens');
  expect(value('elapsed')).not.toBe('0 s');
  expect(document.querySelector('footer [data-readout="reply"]')?.textContent).toContain('+1 waiting');

  const second = wire;                                        // the newer one ends first, as a command does
  await frame({ type: 'end', text: 'Listed', agent: 'system', session_id: 'chat', session_instance: 'one', outcome: {} }, second);
  await progress(12, 5_000, first);
  await waitFor(() => expect(value('context')).toBe('50%'));
  expect(value('output')).toBe('~12 tokens');
}, 20_000);
