/* H532: a hands-free conversation that needs no hand and no eye on the page. A stop phrase that is all
   somebody says ends it and asks nothing; tones say what the microphone does; the pause and the words are
   the owner's, read from the hub. The hub's half of the same cases: tests/test_h532_voice_control.py. */
import React from 'react';
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useVoice } from '../voice';
import { TONES } from '../voice-cues';
import { isStopPhrase, readVoiceConfig, SHIPPED } from '../voice-controls';
import { normalizeChord } from '../shortcuts';
import cases from './voice-control-cases.json';
import { Room } from './support/voice-room';

let voice: ReturnType<typeof useVoice>;
let room: Room;
let heard: Array<{ text: string; stop?: boolean }>;
let posts: number;
let turns: Array<{ text: string; end: (reply: string) => void }>;
let config: any;

function Page(options: Parameters<typeof useVoice>[0]) { voice = useVoice(options); return null; }
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const json = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body, blob: async () => new Blob(['clip'], { type: 'audio/mpeg' }) });
/** The tones that were played, by name, in order. */
function tones(): string[] {
  const notes = room.notes.map((note) => note.hz), out: string[] = [];
  for (let at = 0; at < notes.length;) {
    const name = Object.keys(cases.tones).find((one) => (cases.tones as any)[one].every(([hz]: number[], i: number) => notes[at + i] === hz))!;
    out.push(name); at += (cases.tones as any)[name].length;
  }
  return out;
}

async function begin(options: Parameters<typeof useVoice>[0] = {}, opts?: unknown) {
  render(<Page lang="en" onTurn={(text: string) => new Promise((end) => { turns.push({ text, end }); })} {...options} />);
  await tick(0);
  await act(async () => { await voice.start(opts); });
}
async function say(ms = 900) { room.personFrom = Date.now(); await tick(ms); room.personFrom = null; await tick(1600); }

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  room = new Room(); room.install(); room.clipMs = 1000;
  room.echo = 0;                       // the browser takes Nerva's voice out of the microphone; the tones it does not
  posts = 0; turns = []; heard = []; config = cases.defaults;
  vi.stubGlobal('fetch', vi.fn(async (url: any) => {
    const path = String(url);
    if (path.includes('/api/voice/stt')) return json(heard[posts++] ?? { text: '[silence]' });
    if (path === '/api/voice/config') return config ? json(config) : json({}, 503);
    if (path === '/tts') return json({});
    if (path === '/tts/stream') return json({ enabled: false }, 409);
    return json({ ok: true, stt: true, tts: true });
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('the hub and a page agree', () => {
  it('on what is a stop phrase, on the tones, on the shipped values and on how a key is spelled', () => {
    for (const [text, stop] of cases.stop) expect([text, isStopPhrase(text, cases.defaults.stop_phrases)]).toEqual([text, stop]);
    expect(TONES).toEqual(cases.tones);
    expect(SHIPPED).toEqual(cases.defaults);
    for (const [raw, normal] of cases.chords) expect(normalizeChord(raw as string)).toBe(normal);
  });

  it('and a page keeps the shipped value of whatever the hub answers wrongly', () => {
    expect(readVoiceConfig({ talk_key: 7, cues: 'yes', stop_phrases: 'stop', silence_ms: -1, speech_level: '1' })).toEqual(SHIPPED);
    expect(readVoiceConfig(null)).toEqual(SHIPPED);
    expect(readVoiceConfig({ talk_key: '', stop_phrases: ['enough', 4] })).toEqual({ ...SHIPPED, talk_key: '', stop_phrases: ['enough'] });
  });
});

describe('a stop phrase', () => {
  it('ends hands-free listening and is never asked', async () => {
    heard = [{ text: 'Stop.', stop: true }];
    await begin(); await say();
    expect(posts).toBe(1);
    expect(turns).toEqual([]);
    expect([voice.active, voice.micLive, voice.status, voice.ended, voice.error]).toEqual([false, false, 'off', true, null]);
    await tick(10_000);
    expect(posts).toBe(1);                                  // nobody listens any more
  });

  it('inside a sentence is a question like any other', async () => {
    heard = [{ text: 'stop the backup job' }];
    await begin(); await say();
    expect(turns.map((turn) => turn.text)).toEqual(['stop the backup job']);
    expect(voice.active).toBe(true);
  });

  it('after an answer ends the conversation, and over one ends the answer as well', async () => {
    heard = [{ text: 'tell me about the harbour' }, { text: 'gata', stop: true }];
    const stopped = vi.fn();
    room.clipMs = 8000;
    await begin({ barge: true, onStop: stopped });          // talking over it alone lets the answer be written on
    await say();
    act(() => voice.pushSpeakDelta('The harbour opened in nineteen hundred and nine. It grew'));
    await tick(3000);
    await say(1200);
    expect(stopped).toHaveBeenCalledTimes(1);
    expect(turns).toHaveLength(1);
    expect([voice.active, voice.ended, room.playing]).toEqual([false, true, undefined]);
    await act(async () => { await voice.start(); });
    expect(voice.ended).toBe(false);
  });

  it('said right after the wake word is not asked either', async () => {
    config = { ...cases.defaults, stop_phrases: ['that is all'] };
    await begin({}, { initialTranscript: 'That is all.' });
    await tick(100);
    expect(turns).toEqual([]);
    expect([voice.active, voice.ended]).toEqual([false, true]);
    await act(async () => { await voice.start({ initialTranscript: 'stop' }); });
    await tick(100);
    expect(turns.map((turn) => turn.text)).toEqual(['stop']);     // no longer one of the owner's phrases
  });

  it('spoken into a held button sends nothing', async () => {
    heard = [{ text: 'Stop', stop: true }];
    await begin({}, { hold: true });
    room.personFrom = Date.now(); await tick(800); room.personFrom = null;
    await act(async () => { voice.finish(); });
    await tick(200);
    expect(posts).toBe(1);
    expect(turns).toEqual([]);
    expect(voice.active).toBe(false);
  });
});

describe('tones', () => {
  it('say when to speak, that it was heard, that Nerva works and that it is over', async () => {
    heard = [{ text: 'tell me about the harbour' }, { text: 'stop', stop: true }];
    await begin();
    await tick(1200);
    expect(tones()).toEqual(['start']);
    await say();
    expect(tones()).toEqual(['start', 'stop']);
    await tick(6500);                                       // the answer takes its time
    expect(tones()).toEqual(['start', 'stop', 'thinking', 'thinking', 'thinking']);
    room.notes = [];
    await act(async () => { turns[0].end('In 1909.'); });
    await tick(2500);
    expect(tones()).toEqual(['start']);                     // none over the answer; then it is your turn again
    await say();
    expect(tones()).toEqual(['start', 'stop', 'end']);
  });

  it('are not recorded, and none is taken for somebody who speaks', async () => {
    heard = [{ text: 'what is on today' }];
    await begin();
    await tick(2000);
    const recorder = room.recorders[0], [first, last] = [room.notes[0], room.notes[room.notes.length - 1]];
    expect(recorder.pauses).toHaveLength(1);
    expect(recorder.pauses[0][0]).toBeLessThanOrEqual(first.from);
    expect(recorder.pauses[0][1]).toBeGreaterThanOrEqual(last.to + room.delayMs);
    expect(recorder.state).toBe('recording');               // the pause after a tone did not end the recording
    expect(posts).toBe(0);
  });

  it('do not talk into somebody who speaks at once, and do not come back in every silent round', async () => {
    heard = [{ text: 'what is on today' }];
    await begin(); await say();
    expect(tones()).toEqual(['stop']);
    expect(room.recorders[0].pauses).toEqual([]);
    await act(async () => { turns[0].end('Nothing.'); });
    await tick(30_000);                                     // several rounds in which nobody says anything
    expect(posts).toBeGreaterThan(3);
    expect(tones()).toEqual(['stop', 'start']);
  });

  it('do not answer each other when the hub understands a recording at once', async () => {
    heard = [];                                             // nothing but silence, and no time to work it out
    await begin(); await say(300);
    await tick(20_000);
    expect(tones()).toEqual(['stop']);
  });

  it('are off when the owner or this browser says so', async () => {
    config = { ...cases.defaults, cues: false };
    heard = [{ text: 'stop', stop: true }];
    await begin(); await tick(1000); await say();
    expect(room.notes).toEqual([]);
    expect(voice.ended).toBe(true);
    cleanup(); config = cases.defaults; posts = 0;
    await begin({ cues: false }); await tick(1000); await say();
    expect(room.notes).toEqual([]);
  });

  it('that this browser may not play yet are not made up for later', async () => {
    heard = [{ text: 'what is on today' }];
    const Loud = window.AudioContext as any;
    let made = 0;
    vi.stubGlobal('AudioContext', class extends Loud { constructor() { super(); if (made++) (this as any).state = 'suspended'; } });
    await begin(); await tick(2000); await say();
    expect(room.notes).toEqual([]);
    expect(turns).toHaveLength(1);                          // and the conversation goes on without them
  });
});

it('the pause that ends a sentence is the one the owner set', async () => {
  config = { ...cases.defaults, silence_ms: 3000 };
  heard = [{ text: 'what is on today' }];
  await begin();
  room.personFrom = Date.now(); await tick(900); room.personFrom = null;
  await tick(2700);
  expect(posts).toBe(0);
  await tick(500);
  expect(posts).toBe(1);
});

it('a hub that does not know the question leaves the shipped words and pauses', async () => {
  config = null;
  heard = [{ text: 'what is on today' }];
  await begin(); await say();
  expect(turns).toHaveLength(1);
  expect(voice.config).toEqual(SHIPPED);
});
