// @ts-nocheck
/* H222 — the HUD forwards whether Nerva is listening to the desktop shell's tray and to the
   title of the page: the hub's state from a token-bearing stream (else a poll), or listening
   while this window's own mic is on. In a browser the pages of a hub share one stream. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import React from 'react';
import { render, cleanup, act } from '@testing-library/react';

const apiGet = vi.fn();
const apiFetchOnce = vi.fn();
vi.mock('../api/client', () => ({ apiGet: (...a) => apiGet(...a), apiFetchOnce: (...a) => apiFetchOnce(...a) }));
const pushed = [];
let bridge = true;
vi.mock('../desktop', () => ({ hasDesktopBridge: () => bridge, setDesktopListening: (s) => pushed.push(s) }));

import { useHudRoute } from '../hud-routing';
import { POLL_MS, followListening, followListeningTogether, loudest, readListening, useListeningIndicator } from '../listening';

const enc = new TextEncoder();
function streamOf(chunks) {
  const queue = chunks.map((c) => ({ value: enc.encode(c), done: false }));
  return { ok: true, status: 200, body: { getReader: () => ({ read: async () => queue.shift() || { value: undefined, done: true } }) } };
}
const frame = (o) => `data: ${JSON.stringify({ type: 'listening', ...o })}\n\n`;
const flush = async () => { for (let i = 0; i < 40; i++) await Promise.resolve(); };

beforeEach(() => { cleanup(); apiGet.mockReset(); apiFetchOnce.mockReset(); pushed.length = 0; bridge = true; });
afterEach(() => { vi.useRealTimers(); });

describe('listening indicator — H222', () => {
  it('reads a state and treats anything else as off', () => {
    expect(readListening({ state: 'armed' })).toBe('armed');
    for (const raw of [undefined, null, 'listening', {}, { state: 'LISTENING' }, { state: 1 }]) {
      expect(readListening(raw)).toBe('off');
    }
  });

  it('an open mic outranks everything else', () => {
    expect(loudest('speaking', 'listening', 'armed')).toBe('listening');
    expect(loudest('thinking', 'armed')).toBe('armed');
    expect(loudest('speaking', 'thinking')).toBe('thinking');
    expect(loudest('off', 'speaking')).toBe('speaking');
    expect(loudest()).toBe('off');
  });

  it('follows the stream with the HUD token path, then polls when it ends', async () => {
    vi.useFakeTimers();
    apiFetchOnce.mockResolvedValue(streamOf([frame({ state: 'armed', seq: 1 }), ': keepalive\n\n',
      'data: {not json}\n\n', frame({ state: 'listening', seq: 2 }).slice(0, 20), frame({ state: 'listening', seq: 2 }).slice(20),
      `data: ${JSON.stringify({ type: 'other', state: 'speaking' })}\n\n`]));
    apiGet.mockResolvedValue({ state: 'thinking' });
    const seen = [];
    const stop = followListening((s) => seen.push(s));
    await flush();
    expect(apiFetchOnce).toHaveBeenCalledWith('/api/voice/listening/stream', expect.objectContaining({ accept: 'text/event-stream' }));
    expect(apiGet).toHaveBeenCalledWith('/api/voice/listening');      // the stream ended: poll
    await flush();
    // a frame of another type is not a listening state
    expect(seen).toEqual(['armed', 'listening', 'thinking']);
    apiGet.mockClear();
    await act(async () => { vi.advanceTimersByTime(POLL_MS); await flush(); });
    expect(apiGet).toHaveBeenCalledTimes(1);
    stop();
    apiGet.mockClear();
    await act(async () => { vi.advanceTimersByTime(POLL_MS * 3); await flush(); });
    expect(apiGet).not.toHaveBeenCalled();
  });

  it('polls when the stream is refused, and keeps the last state through a failed poll', async () => {
    vi.useFakeTimers();
    apiFetchOnce.mockResolvedValue({ ok: false, status: 401, body: null });
    apiGet.mockResolvedValueOnce({ state: 'armed' }).mockRejectedValueOnce(new Error('down'));
    const seen = [];
    const stop = followListening((s) => seen.push(s));
    await flush();
    expect(seen).toEqual(['armed']);
    await act(async () => { vi.advanceTimersByTime(POLL_MS); await flush(); });
    expect(seen).toEqual(['armed']);
    expect(apiGet).toHaveBeenCalledTimes(2);
    stop();
  });

  it('a refused stream is not read, whatever its body says', async () => {
    apiFetchOnce.mockResolvedValue({ ...streamOf([frame({ state: 'listening', seq: 1 })]), ok: false, status: 401 });
    apiGet.mockResolvedValue({ state: 'off' });
    const seen = [];
    const stop = followListening((s) => seen.push(s));
    await flush();
    expect(seen).toEqual(['off']);
    stop();
  });

  it('a stopped follower reports nothing more', async () => {
    let release;
    apiFetchOnce.mockReturnValue(new Promise((r) => { release = r; }));
    const seen = [];
    const stop = followListening((s) => seen.push(s));
    stop();
    release(streamOf([frame({ state: 'listening', seq: 1 })]));
    await flush();
    expect(seen).toEqual([]);
    expect(apiGet).not.toHaveBeenCalled();
  });

  it('in the desktop app it pushes the loudest of the hub and its own mic to the tray', async () => {
    apiFetchOnce.mockResolvedValue(streamOf([frame({ state: 'armed', seq: 1 })]));
    apiGet.mockResolvedValue({ state: 'armed' });
    function Probe({ mic, demo = false }) { useListeningIndicator(demo, mic); return null; }
    const { rerender, unmount } = render(<Probe mic={false} />);
    await act(async () => { await flush(); });
    expect(pushed[pushed.length - 1]).toBe('armed');
    rerender(<Probe mic={true} />);
    expect(pushed[pushed.length - 1]).toBe('listening');
    rerender(<Probe mic={true} demo={true} />);
    expect(pushed[pushed.length - 1]).toBe('off');
    rerender(<Probe mic={true} />);
    expect(pushed[pushed.length - 1]).toBe('listening');
    unmount();                                            // a closing window leaves nothing lit
    expect(pushed[pushed.length - 1]).toBe('off');
  });

  it('tries the stream again after a poll, so a hub that was restarted is followed again', async () => {
    vi.useFakeTimers();
    apiFetchOnce.mockRejectedValueOnce(new Error('restarting')).mockResolvedValue(streamOf([frame({ state: 'listening', seq: 1 })]));
    apiGet.mockResolvedValueOnce({ state: 'off' }).mockReturnValue(new Promise(() => {}));
    const seen = [];
    const stop = followListening((s) => seen.push(s));
    await flush();
    expect(seen).toEqual(['off']);
    await act(async () => { vi.advanceTimersByTime(POLL_MS); await flush(); });
    expect(seen).toEqual(['off', 'listening']);
    stop();
  });
});

describe('the title of a page that is hidden — H222', () => {
  function Page({ mic = false, waiting = false, demo = false, lang = 'en' }) {
    useHudRoute(false, lang);
    useListeningIndicator(demo, mic, waiting);
    return null;
  }
  /** One stream that stays open, and what sends a state on it. */
  function openStream() {
    const waiting = [];
    apiFetchOnce.mockResolvedValue({ ok: true, status: 200, body: { getReader: () => ({ read: () => new Promise((r) => waiting.push(r)) }) } });
    return (state) => act(async () => { waiting.shift()({ value: enc.encode(frame({ state, seq: 1 })), done: false }); await flush(); });
  }
  const hidden = vi.spyOn(document, 'visibilityState', 'get');
  beforeEach(() => { bridge = false; window.history.replaceState(null, '', '/v2/cockpit'); hidden.mockReturnValue('hidden'); });
  // a browser on the hub's own address has locks, and one page alone gets its turn at once
  beforeEach(() => { Object.defineProperty(navigator, 'locks', { value: { request: (_name, _how, run) => run() }, configurable: true }); });
  afterEach(() => { delete navigator.locks; });

  it('says that the hub has a microphone open, and stops when it is closed', async () => {
    const send = openStream();
    render(<Page />);
    await act(async () => { await flush(); });
    expect(document.title).toBe('Today · Nerva');
    await send('armed');
    expect(document.title).toBe('● mic open · Today · Nerva');
    await send('listening');
    expect(document.title).toBe('● mic open · Today · Nerva');
    act(() => { window.history.pushState(null, '', '/v2/memory'); window.dispatchEvent(new PopStateEvent('popstate')); });
    expect(document.title).toBe('● mic open · Memory · Nerva');
    await send('speaking');
    expect(document.title).toBe('Memory · Nerva');
    await send('off');
    expect(document.title).toBe('Memory · Nerva');
    expect(pushed).toEqual([]);                           // there is no tray
  });

  it('says it for its own microphone too, also while it only waits for the wake word, in the language of the page', async () => {
    openStream();
    const { rerender, unmount } = render(<Page mic />);
    expect(document.title).toBe('● mic open · Today · Nerva');
    rerender(<Page />);
    expect(document.title).toBe('Today · Nerva');
    rerender(<Page waiting lang="ro" />);
    expect(document.title).toMatch(/^● microfon deschis · /);
    rerender(<Page mic demo />);
    expect(document.title).toBe('Today · Nerva');
    unmount();
  });

  it('in demo mode it asks the hub nothing', async () => {
    render(<Page demo />);
    await act(async () => { await flush(); });
    expect(apiFetchOnce).not.toHaveBeenCalled();
    expect(apiGet).not.toHaveBeenCalled();
  });

  it('where pages cannot share a stream each asks now and then, and holds none of the few connections to the hub', async () => {
    vi.useFakeTimers();
    openStream();
    apiGet.mockResolvedValue({ state: 'armed' });
    vi.stubGlobal('BroadcastChannel', undefined);         // plain http from another computer has no navigator.locks either
    try {
      const seen = [];
      const stop = followListeningTogether((s) => seen.push(s));
      await flush();
      await act(async () => { vi.advanceTimersByTime(POLL_MS); await flush(); });
      expect(seen).toEqual(['armed', 'armed']);
      expect(apiFetchOnce).not.toHaveBeenCalled();
      stop();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('several pages of a hub share one stream, and another takes over when the page that has it is closed', async () => {
    const channels = new Set();
    vi.stubGlobal('BroadcastChannel', class {
      constructor(name) { this.name = name; channels.add(this); }
      postMessage(data) { for (const c of channels) if (c !== this && c.name === this.name) c.onmessage?.({ data }); }
      close() { channels.delete(this); }
    });
    const turns = [];
    let held = false;
    const next = () => {
      const turn = held ? null : turns.shift();
      if (!turn) return;
      held = true;
      turn.run().then(() => { held = false; turn.end(); next(); });
    };
    const locks = { request: (_name, { signal }, run) => new Promise((end, fail) => {
      const turn = { run, end };
      signal.addEventListener('abort', () => { const at = turns.indexOf(turn); if (at >= 0) { turns.splice(at, 1); fail(new Error('aborted')); } });
      turns.push(turn);
      next();
    }) };
    const before = Object.getOwnPropertyDescriptor(navigator, 'locks');
    Object.defineProperty(navigator, 'locks', { value: locks, configurable: true });
    try {
      const send = openStream();
      const seen = { a: [], b: [], c: [] };
      const closeA = followListeningTogether((s) => seen.a.push(s));
      const closeB = followListeningTogether((s) => seen.b.push(s));
      await flush();
      await send('armed');
      expect([seen.a, seen.b]).toEqual([['armed'], ['armed']]);
      const closeC = followListeningTogether((s) => seen.c.push(s));     // opened later: it is told
      expect(seen.c).toEqual(['armed']);
      expect(apiFetchOnce).toHaveBeenCalledTimes(1);
      closeC();
      closeA();
      await flush();
      expect(apiFetchOnce).toHaveBeenCalledTimes(2);
      const again = openStream();
      closeB();
      expect(channels.size).toBe(0);
      void again;
    } finally {
      vi.unstubAllGlobals();
      if (before) Object.defineProperty(navigator, 'locks', before); else delete navigator.locks;
    }
  });
});
