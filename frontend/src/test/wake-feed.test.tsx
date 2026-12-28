/* H533 — a page that waits for the wake word has its own hub listen: the owner's words, no other service. */
import { act, cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { matchWakePhrase, useVoice } from '../voice';
import { FEED, PIECE, toHubSound } from '../wake-feed';

let tap: any;
const tracks = { stop: vi.fn() };
class FakeContext {
  sampleRate = 48_000;
  destination = {};
  createMediaStreamSource() { return { connect: vi.fn(), disconnect: vi.fn() }; }
  createScriptProcessor() { tap = { connect: vi.fn(), disconnect: vi.fn(), onaudioprocess: null }; return tap; }
  createAnalyser() { return { connect: vi.fn(), disconnect: vi.fn(), fftSize: 0, getByteTimeDomainData: vi.fn(), getFloatTimeDomainData: vi.fn() }; }
  close() { return Promise.resolve(); }
  resume() { return Promise.resolve(); }
}
const json = (body: any, status = 200) => new Response(JSON.stringify(body), { status });
/** 48 kHz sound for one piece of what is sent. */
const sound = async () => { await act(async () => { tap?.onaudioprocess?.({ inputBuffer: { getChannelData: () => new Float32Array(PIECE * 3).fill(0.5) } }); }); };

let state: any;
let feed: (request: any) => Response;
let words: any[];
function Page({ onTurn }: { onTurn: (text: string) => Promise<string> }) {
  state = useVoice({ wakeWord: true, wakeBy: 'hub', mode: 'ptt', ttsSource: 'off', onTurn });
  return null;
}

beforeEach(() => {
  tap = undefined; tracks.stop.mockClear(); words = [{ word: 'nerva', heard: true }];
  feed = () => json({ heard: null });
  vi.stubGlobal('AudioContext', FakeContext);
  vi.stubGlobal('MediaRecorder', class { static isTypeSupported() { return true; } });
  vi.stubGlobal('SpeechRecognition', class { constructor() { throw new Error('the browser’s own recognition was used'); } });
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [tracks], getAudioTracks: () => [tracks] })) } });
  global.fetch = vi.fn(async (input: any, init: any) => {
    const url = String(input);
    if (url.includes(FEED)) return feed({ url, ...init });
    if (url.endsWith('/api/voice/wake')) return json({ words });
    if (url.endsWith('/api/voice/capabilities')) return json({ stt: true, tts: true });
    return json({ ok: true });
  }) as any;
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('the wake word of a page', () => {
  it('is heard by the hub, and what was said in the same breath is asked', async () => {
    const onTurn = vi.fn(async () => '');
    render(<Page onTurn={onTurn} />);
    await waitFor(() => expect(state.standby).toBe(true));
    const sent: any[] = [];
    feed = (request) => { sent.push(request); return json(sent.length < 2 ? { heard: null } : { heard: 'nerva', said: 'what time is it?' }); };
    await sound();
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0].url).toContain('client=');
    expect(sent[0].body).toBeInstanceOf(Int16Array);
    expect(sent[0].body).toHaveLength(PIECE);
    expect(sent[0].body[0]).toBe(16384);
    expect(onTurn).not.toHaveBeenCalled();
    await sound();
    await waitFor(() => expect(onTurn).toHaveBeenCalledWith('what time is it?'));
    expect(tracks.stop).toHaveBeenCalled();
  });

  it('closes when it is stopped from another place, and says so', async () => {
    render(<Page onTurn={async () => ''} />);
    await waitFor(() => expect(state.standby).toBe(true));
    feed = () => json({ error: 'no_lease' }, 409);
    await sound();
    await waitFor(() => expect(state.error).toBe('The microphone was stopped from another place.'));
    expect(state.standby).toBe(false);
    expect(tracks.stop).toHaveBeenCalled();
  });

  it('opens no microphone when the hub can hear none of the words', async () => {
    words = [{ word: 'nerva', heard: false }];
    render(<Page onTurn={async () => ''} />);
    await waitFor(() => expect(state.error).toMatch(/none of your wake words/));
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
  });

  it('makes 16 kHz samples of any rate', () => {
    expect(toHubSound(new Float32Array(441).fill(-1), 44_100)).toHaveLength(160);
    expect([...toHubSound(new Float32Array([0, 1, 2, 0, 0, 0]), 48_000)]).toEqual([32767, 0]);
  });

  it('matches the owner’s words when the browser listens', () => {
    const own = ['Friday', 'casă', 'a+b'];
    expect(matchWakePhrase('hey friday, read my mail', own)).toEqual({ triggered: true, remainder: 'read my mail' });
    expect(matchWakePhrase('Casă, lumina', own)).toEqual({ triggered: true, remainder: 'lumina' });
    for (const other of ['hey jarvis', 'fridays', 'aab', 'casăi']) expect(matchWakePhrase(other, own).triggered).toBe(false);
    expect(matchWakePhrase('anything', []).triggered).toBe(false);
  });
});
