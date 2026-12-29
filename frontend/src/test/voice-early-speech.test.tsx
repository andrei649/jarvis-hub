/* H527: the reply is heard before it is finished, Nerva's own voice coming back into the microphone
   does not interrupt it, and a person who talks over it does. */
import React from 'react';
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useVoice } from '../voice';
import { Room } from './support/voice-room';

let voice: ReturnType<typeof useVoice>;
let room: Room;
let said: string[];
let finishTurn: (reply: string) => void;

function Page(options: Parameters<typeof useVoice>[0]) {
  voice = useVoice(options);
  return null;
}

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const json = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body, blob: async () => new Blob(['clip'], { type: 'audio/mpeg' }) });

/** Hands-free listening, a spoken question, and an answer that is still being written. */
async function askedByVoice(options: Parameters<typeof useVoice>[0] = {}) {
  render(<Page lang="en" barge onTurn={() => new Promise((resolve) => { finishTurn = resolve; })} {...options} />);
  await tick(0);
  await act(async () => { await voice.start(); });
  room.personFrom = Date.now();
  await tick(900);
  room.personFrom = null;
  await tick(1600);
  expect(voice.busy).toBe(true);
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  room = new Room(); room.install(); said = [];
  vi.stubGlobal('fetch', vi.fn(async (url: any, init: any) => {
    if (String(url).includes('/api/voice/stt')) return json({ text: 'tell me about the harbour' });
    if (String(url) === '/tts') { said.push(JSON.parse(init.body).text); return json({}); }
    if (String(url) === '/tts/stream') return json({ enabled: false }, 409);
    return json({ ok: true, stt: true, tts: true });
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('early speech', () => {
  it('speaks the first sentence while the rest is still being written, and says how soon it was heard', async () => {
    await askedByVoice();
    act(() => voice.pushSpeakDelta('The harbour opened '));
    await tick(300);
    expect(room.clips).toHaveLength(0);
    act(() => voice.pushSpeakDelta('in 1909. It grew'));
    await tick(40);
    expect(said).toEqual(['The harbour opened in 1909.']);
    expect(room.playing).toBeDefined();
    expect(voice.sounding).toBe(true);
    expect(voice.measured?.firstSoundMs).toBeGreaterThanOrEqual(300);
    expect(voice.measured?.firstSoundMs).toBeLessThan(400);
  });
});

describe('Nerva’s own voice in the microphone', () => {
  it.each([[0.5, 120], [1.4, 440], [0.05, 40]])('does not interrupt it: %f as loud, %i ms later; a person over it does', async (echo, delayMs) => {
    room.echo = echo; room.delayMs = delayMs;
    if (echo > 1) room.personLevel = 0.9;            // over a voice that loud you have to raise yours
    await askedByVoice();
    act(() => voice.pushSpeakDelta('The harbour opened in 1909. It grew'));
    await tick(5000);
    expect(room.playing).toBeDefined();
    expect(voice.bargeInterrupted).toBe(false);
    room.personFrom = Date.now();
    let waited = 0;
    while (room.playing && waited < 2000) { await tick(20); waited += 20; }
    expect(waited).toBeLessThanOrEqual(1000);
    expect(voice.bargeInterrupted).toBe(true);
    expect(voice.reading).toBe(false);
  });

  it('is not taken for a person when the browser speaks and nobody can measure it; a raised voice is', async () => {
    room.echo = 0.4;
    await askedByVoice({ ttsSource: 'browser' });
    act(() => voice.pushSpeakDelta('The harbour opened in 1909. It grew'));
    await tick(5000);
    expect(room.utterances).toHaveLength(1);
    expect(room.utterances[0].to).toBeGreaterThan(Date.now());
    room.personLevel = 0.7; room.personFrom = Date.now();
    await tick(1200);
    expect(voice.bargeInterrupted).toBe(true);
    expect(room.utterances[0].to).toBeLessThan(Date.now());
  });

  it('leaves the reply alone when barge-in is off, however loud the room is', async () => {
    await askedByVoice({ barge: false });
    act(() => voice.pushSpeakDelta('The harbour opened in 1909. It grew'));
    await tick(500);
    room.personFrom = Date.now();
    await tick(3000);
    expect(room.playing).toBeDefined();
  });

  it('is measured for the voice settings once the reply has ended', async () => {
    room.clipMs = 5000;
    await askedByVoice();
    act(() => voice.pushSpeakDelta('The harbour opened in 1909. '));
    await tick(4000);
    await act(async () => { finishTurn('The harbour opened in 1909.'); });
    await tick(1500);
    expect(voice.measured?.delayMs).toBe(120);
    expect(voice.measured?.echo).toBeGreaterThan(0.4);
    expect(voice.measured?.echo).toBeLessThan(0.8);
  });
});

it('talk in the room while Nerva still works, before it has said anything, stops nothing', async () => {
  await askedByVoice();
  room.personFrom = Date.now();
  await tick(3000);
  room.personFrom = null;
  await tick(200);
  act(() => voice.pushSpeakDelta('The harbour opened in 1909. It grew'));
  await tick(500);
  expect(voice.bargeInterrupted).toBe(false);
  expect(room.playing).toBeDefined();
});
