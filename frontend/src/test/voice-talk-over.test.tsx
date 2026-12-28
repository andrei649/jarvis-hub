/* H611: somebody who talks over an answer is heard from their first word, stops the answer that is still
   being written, and what Nerva itself was saying is never taken for their question. */
import React from 'react';
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { isOwnSpeech, useVoice } from '../voice';
import shared from './barge-cases.json';
import { Room } from './support/voice-room';

let voice: ReturnType<typeof useVoice>;
let room: Room;
let transcripts: string[];
let recordings: Array<{ from: number; to: number }>;
let turns: Array<{ text: string; end: (reply: string) => void }>;

function Page(options: Parameters<typeof useVoice>[0]) {
  voice = useVoice(options);
  return null;
}

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const json = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body, blob: async () => new Blob(['clip'], { type: 'audio/mpeg' }) });
const ANSWER = 'The harbour opened in nineteen hundred and nine. It grew';

/** A spoken question whose answer is being read while the rest of it is still being written. */
async function answering(options: Parameters<typeof useVoice>[0] = {}) {
  render(<Page lang="en" barge onTurn={(text: string) => new Promise((end) => { turns.push({ text, end }); })} {...options} />);
  await tick(0);
  await act(async () => { await voice.start(); });
  room.personFrom = Date.now(); await tick(900);
  room.personFrom = null; await tick(1600);
  expect(turns).toHaveLength(1);
  act(() => voice.pushSpeakDelta(ANSWER));
  await tick(3000);
  expect(room.playing).toBeDefined();
}

/** A person talks for *ms* from now on, then is silent long enough to be answered. */
async function talkOver(ms: number) {
  const from = Date.now();
  room.personFrom = from; await tick(ms);
  room.personFrom = null; await tick(1600);
  return from;
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  room = new Room(); room.install(); recordings = []; turns = [];
  transcripts = ['tell me about the harbour', 'only the last one please'];
  vi.stubGlobal('fetch', vi.fn(async (url: any, init: any) => {
    if (String(url).includes('/api/voice/stt')) {
      const [from, to] = (await init.body.text()).split(' ')[0].split('-').map(Number);
      recordings.push({ from, to });
      return json({ text: transcripts[recordings.length - 1] ?? '' });
    }
    if (String(url) === '/tts') return json({});
    if (String(url) === '/tts/stream') return json({ enabled: false }, 409);
    return json({ ok: true, stt: true, tts: true });
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('talking over an answer that is still being written', () => {
  it('stops it once, hears the new question from its first word and asks it when the old answer has ended', async () => {
    const stopped = vi.fn(() => setTimeout(() => turns[0].end(''), 300));
    await answering({ onInterrupt: stopped });
    const from = await talkOver(1500);
    expect(stopped).toHaveBeenCalledTimes(1);
    expect(room.clips).toHaveLength(1);
    expect(recordings).toHaveLength(2);
    expect(recordings[1].from - from).toBeLessThanOrEqual(120);
    expect(recordings[1].from - from).toBeGreaterThan(-2500);         // and holds little of Nerva's own voice
    expect(recordings[1].to - from).toBeGreaterThan(1500);
    expect(turns.map((turn) => turn.text)).toEqual(['tell me about the harbour', 'only the last one please']);
    // Late words of the old answer are not read into the new one.
    act(() => voice.pushSpeakDelta('Pier two is '));
    await tick(200);
    act(() => voice.pushSpeakDelta('still open. Yes'));
    await tick(200);
    expect(room.clips).toHaveLength(2);
  });

  it('with only silence asked for, the answer goes on and the question waits for its end', async () => {
    await answering();
    await talkOver(1500);
    expect(room.playing).toBeUndefined();
    expect(turns).toHaveLength(1);
    expect(voice.waiting).toBe(true);
    await act(async () => { turns[0].end('The harbour opened in nineteen hundred and nine. It grew.'); });
    await tick(200);
    expect(voice.waiting).toBe(false);
    expect(turns).toHaveLength(2);
    expect(room.clips).toHaveLength(1);           // what was talked over is not taken up again
  });

  it('waits no longer once listening is switched off, though the old answer is still being written', async () => {
    await answering();
    await talkOver(1500);
    expect(voice.waiting).toBe(true);
    act(() => voice.stop());
    expect(voice.waiting).toBe(false);
  });

  it('hears a question over the reading of an answer that is already written', async () => {
    const stopped = vi.fn();
    await answering({ onInterrupt: stopped });
    await act(async () => { turns[0].end(`${ANSWER}.`); });
    await talkOver(1200);
    expect(turns.map((turn) => turn.text)).toEqual(['tell me about the harbour', 'only the last one please']);
  });

  it('records nothing of a cough, and the answer is read on', async () => {
    const stopped = vi.fn();
    await answering({ onInterrupt: stopped });
    room.personFrom = Date.now(); await tick(200);
    room.personFrom = null; await tick(1200);
    expect(stopped).not.toHaveBeenCalled();
    expect(room.playing).toBeDefined();
    expect(recordings).toHaveLength(1);
    expect(room.recorders.every((recorder) => recorder.state === 'inactive')).toBe(true);
  });

  it('throws the interruption away when listening is switched off meanwhile', async () => {
    await answering({ onInterrupt: () => turns[0].end('') });
    room.personFrom = Date.now(); await tick(900);
    expect(voice.status).toBe('listening');
    act(() => voice.stop());
    room.personFrom = null; await tick(2000);
    expect(recordings).toHaveLength(1);
    expect(turns).toHaveLength(1);
    expect(room.recorders.every((recorder) => recorder.state === 'inactive')).toBe(true);
  });

  it('with push-to-talk it stops the answer and records nothing: you press to speak', async () => {
    const stopped = vi.fn(() => turns[0].end(''));
    await answering({ mode: 'ptt', onInterrupt: stopped });
    await talkOver(1200);
    expect(stopped).toHaveBeenCalledTimes(1);
    expect(recordings).toHaveLength(1);
    expect(voice.active).toBe(false);
  });
});

describe('what Nerva was just saying', () => {
  it('is no question when it comes back as a transcript, and the page says so', async () => {
    transcripts[1] = 'harbour opened in nineteen hundred and nine';
    await answering({ onInterrupt: () => turns[0].end('') });
    await talkOver(1500);
    expect(recordings).toHaveLength(2);
    expect(turns).toHaveLength(1);
    expect(voice.heardItself).toBe(true);
    expect(voice.status).toBe('listening');
  });

  it.each(shared.own_speech as Array<[string, boolean]>)('%s: %s', (transcript, own) => { expect(isOwnSpeech(transcript, shared.spoken)).toBe(own); });
});
