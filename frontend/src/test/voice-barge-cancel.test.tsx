/* H611, the whole page: talking over the answer stops its turn on the hub through the page's own Stop,
   and the new sentence is asked as the next question. */
import React from 'react';
import { webcrypto } from 'node:crypto';
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from '../app';
import { Room } from './support/voice-room';

const streams: Array<{ body: any; turn: string; aborted: () => boolean; event: (frame: any) => void }> = [];
vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => ({}), createLatestRefreshRunner: () => ({ refresh: () => {}, stop: () => {} }) }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));
vi.mock('../gap', () => ({ FirstRunGate: () => null }));
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>();
  const postStream = (_path: string, body: any, event: (frame: any) => void, opts: any) => new Promise<void>(() => {
    streams.push({ body, event, turn: opts.turnId ?? opts.headers['X-Nerva-Turn-Id'], aborted: () => opts.signal.aborted });
  });
  return { ...actual, apiGet: () => Promise.resolve({}), postStream, postReconnectStream: postStream };
});

let room: Room;
let stops: any[];
let transcripts: string[];
/** In short steps: the page is drawn again only between two of them. */
const tick = async (ms: number) => { for (let left = ms; left > 0; left -= 40) await act(async () => { await vi.advanceTimersByTimeAsync(Math.min(40, left)); }); };

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  vi.stubGlobal('crypto', webcrypto);
  room = new Room(); room.install();
  streams.length = 0; stops = []; transcripts = ['tell me about the harbour', 'only the last one please'];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: any = {}) => {
    const path = String(url).replace(/^https?:\/\/[^/]+/, '');
    if (path === '/chat/interrupt') { stops.push(JSON.parse(init.body)); return Response.json({ ok: true, interrupted: 1 }); }
    if (path.startsWith('/api/voice/stt')) return Response.json({ text: transcripts.shift() ?? '' });
    if (path === '/api/voice/capabilities') return Response.json({ stt: true, tts: true });
    if (path === '/tts') return { ok: true, status: 200, blob: async () => new Blob(['clip'], { type: 'audio/mpeg' }) };
    if (path === '/tts/stream') return Response.json({ enabled: false }, { status: 409 });
    return Response.json({ ok: true });
  }));
  localStorage.clear(); sessionStorage.clear();
  history.replaceState(null, '', '/v2/chat');
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

/** A question by voice whose answer is being read while the hub still writes it. */
async function answering(saved: Record<string, string>) {
  localStorage.setItem('hud.voice', JSON.stringify({ mode: 'hands-free', tts: 'server', lang: 'en', wake: 'off', ...saved }));
  render(<App />);
  await tick(50);
  act(() => { window.dispatchEvent(new CustomEvent('nerva:session-selected', { detail: { sessionId: 'chat', sessionInstance: 'one', turns: [] } })); });
  await act(async () => { screen.getByRole('button', { name: /^Voice/ }).click(); });
  await tick(50);
  room.personFrom = Date.now(); await tick(900);
  room.personFrom = null; await tick(1600);
  expect(streams).toHaveLength(1);
  act(() => { streams[0].event({ type: 'start', agent: 'jarvis' }); streams[0].event({ type: 'token', text: 'The harbour opened in 1909. It grew' }); });
  await tick(3000);
  expect(room.playing).toBeDefined();
}

async function talkOver() {
  room.personFrom = Date.now(); await tick(1200);
  room.personFrom = null; await tick(1600);
}
const ended = { type: 'end', text: 'Interrupted. Nothing more was done for this message.', agent: 'jarvis', session_id: 'chat', session_instance: 'one',
  notices: [{ code: 'turn_interrupted', text: 'You stopped this turn.' }] };

it('talking over the answer stops its turn on the hub, keeps what was written and asks the new question', async () => {
  // what every page saved before this was on; it was never chosen
  await answering({ barge: 'off' });
  room.personFrom = Date.now(); await tick(1000);
  expect(room.playing).toBeUndefined();
  // that turn, and nothing is held back: the next question is already being said
  expect(stops).toEqual([{ turn_id: streams[0].turn }]);
  act(() => streams[0].event(ended));
  room.personFrom = null; await tick(1700);
  expect(streams).toHaveLength(2);
  expect(streams[1].body).toMatchObject({ message: 'only the last one please', session_id: 'chat' });
  const replies = [...document.querySelectorAll('[data-turn="reply"]')].map((row) => row.textContent);
  expect(replies[0]).toContain('The harbour opened in 1909. It grew');
  expect(stops).toHaveLength(1);
});

it('a hub that never confirms the stop does not keep the new question for ever, and the page says it is not sure', async () => {
  await answering({});
  await talkOver();
  await tick(800);
  expect(streams[0].aborted()).toBe(true);
  expect(document.body.textContent).toContain('An already running step may still finish');
  expect(streams).toHaveLength(2);
});

it('set to only be quiet, the turn goes on and nothing is stopped on the hub', async () => {
  await answering({ talkOver: 'quiet' });
  await talkOver();
  expect(room.playing).toBeUndefined();
  expect(stops).toEqual([]);
  expect(streams).toHaveLength(1);
  act(() => streams[0].event({ type: 'end', text: 'The harbour opened in 1909. It grew.', agent: 'jarvis', session_id: 'chat', session_instance: 'one' }));
  await tick(300);
  expect(streams[1].body.message).toBe('only the last one please');
});

it('set to off, the answer is read to its end', async () => {
  await answering({ talkOver: 'off' });
  await talkOver();
  expect(room.playing).toBeDefined();
  expect(stops).toEqual([]);
});
