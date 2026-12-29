// @ts-nocheck
/* Hold to talk on the briefing wall: hold, speak, let go, and what was said is answered once.

   The real wall button drives the real `useVoice()` here; only the browser's audio and the hub are
   fakes. The recorder never stops by itself and the meter reads what the test says, so a sentence
   that reaches the hub got there because the button was let go. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { render, fireEvent, act } from '@testing-library/react';

vi.mock('../api/ttsStream', () => ({ streamTts: vi.fn(async () => 'disabled') }));

import { streamTts } from '../api/ttsStream';
import { useVoice } from '../voice';
import { BriefingWall } from '../wall';

const SPEECH = 0.3;
let level = 0;              // what the microphone meter reads (RMS)
let meterState = 'running';
let recorders: any[] = [];
let players: any[] = [];
let track: any;
let sttText = 'what is on today';
let sttGate: null | Promise<void> = null;
let openMic: () => Promise<any>;
let voice: any;

const calls = (path: string) => (global.fetch as any).mock.calls.filter(([url]) => String(url).startsWith(path));
const json = (data: any, status = 200) => ({ ok: status < 400, status, json: async () => data, blob: async () => new Blob(['mp3'], { type: 'audio/mpeg' }) });

class HeldRecorder {
  static isTypeSupported = () => true;
  static silent = false;     // a recorder whose `stop` event never arrives
  state = 'inactive';
  ondataavailable: any = null;
  onstop: any = null;
  constructor(public stream: any) { recorders.push(this); }
  start() { this.state = 'recording'; }
  stop() {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    setTimeout(() => {
      this.ondataavailable?.({ data: new Blob(['x'.repeat(4096)], { type: 'audio/webm' }) });
      if (!HeldRecorder.silent) this.onstop?.();
    }, 5);
  }
}

class Meter {
  get state() { return meterState; }
  resume() {}
  close() {}
  createMediaStreamSource() { return { connect() {} }; }
  createAnalyser() {
    return { fftSize: 1024, getByteTimeDomainData: (buf: Uint8Array) => buf.fill(Math.round(128 + level * 128)) };
  }
}

class Player {
  onended: any = null;
  pause = vi.fn();
  constructor() { players.push(this); }
  play() { return Promise.resolve(); }
}

const tick = (ms = 60) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

const AGENTS = [{ id: 'jarvis', name: 'Jarvis', tier: 'CNS', status: 'idle' }];
function Wall({ opts, mic = 'on', trusted = true, up = true }: any) {
  voice = useVoice({ lang: 'en', micMuted: mic === 'off', ...opts });
  return up
    ? <BriefingWall agents={AGENTS} tasks={[]} serverUp clock={new Date(0)} trust={{ mic }} sources={{ tasks: true, trust: trusted }} voice={voice} />
    : <p>cockpit</p>;
}
async function wall(opts: any = {}) {
  const view = render(<Wall opts={opts} />);
  await tick();
  return { ...view, button: () => view.container.querySelector('.wl-ptt') as HTMLButtonElement,
    change: async (props: any) => { view.rerender(<Wall opts={opts} {...props} />); await tick(); } };
}
/** Hold the button and speak for a moment. */
async function holdAndSpeak(w: any) {
  fireEvent.pointerDown(w.button());
  await tick();
  level = SPEECH;
  await tick(600);
}
async function letGo(w: any) {
  fireEvent.pointerUp(w.button());
  level = 0;
  await tick(120);
}

beforeEach(() => {
  vi.useFakeTimers();
  level = 0; meterState = 'running'; recorders = []; players = []; sttText = 'what is on today'; sttGate = null;
  HeldRecorder.silent = false;
  track = { stop: vi.fn() };
  openMic = async () => ({ getTracks: () => [track] });
  HTMLCanvasElement.prototype.getContext = vi.fn(() => null);
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: vi.fn(() => openMic()) } });
  for (const [name, value] of [['MediaRecorder', HeldRecorder], ['AudioContext', Meter], ['Audio', Player]] as any) {
    Object.defineProperty(window, name, { configurable: true, value });
  }
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:reply');
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  global.fetch = vi.fn(async (url: any) => {
    if (String(url).startsWith('/api/voice/stt')) { const text = sttText; if (sttGate) await sttGate; return json({ text }); }
    if (String(url).startsWith('/api/voice/capabilities')) return json({ stt: true, tts: true });
    return json({});
  }) as any;
});
afterEach(() => { vi.useRealTimers(); });

describe('letting go of the talk button', () => {
  it('sends what was said once, and the spoken reply plays to its end', async () => {
    const onTurn = vi.fn(async () => 'Two meetings.');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    expect(w.button().textContent).toBe('listening…');
    expect(w.container.textContent).toContain('MIC · OPEN');
    expect(calls('/api/voice/stt')).toHaveLength(0);

    await letGo(w);
    expect(calls('/api/voice/stt')).toHaveLength(1);
    expect(onTurn).toHaveBeenCalledTimes(1);
    expect(onTurn.mock.calls[0][0]).toBe('what is on today');
    // the microphone closed on release, and the wall says so while the reply plays
    expect(track.stop).toHaveBeenCalled();
    expect(w.container.textContent).toContain('MIC · IDLE');
    expect(calls('/api/voice/mic/stop')).toHaveLength(1);

    expect(calls('/tts')).toHaveLength(1);
    await tick(20000);                          // a long reply is still playing
    expect(players).toHaveLength(1);
    expect(players[0].pause).not.toHaveBeenCalled();
    expect(voice.status).toBe('speaking');
    await act(async () => { players[0].onended(); });
    await tick(20000);
    expect(voice.status).toBe('off');
    expect(voice.active).toBe(false);
    expect(recorders).toHaveLength(1);          // one hold is one turn
    expect(calls('/api/voice/stt')).toHaveLength(1);
    expect(onTurn).toHaveBeenCalledTimes(1);
  });

  it('works the same from the keyboard', async () => {
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    fireEvent.keyDown(w.button(), { key: ' ' });
    await tick();
    level = SPEECH;
    await tick(300);
    fireEvent.keyUp(w.button(), { key: ' ' });
    await tick(120);
    expect(onTurn).toHaveBeenCalledTimes(1);
  });

  it('keeps one recording through a pause while the button is held', async () => {
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    await tick();
    fireEvent.pointerDown(w.button());
    await tick(9000);                           // thinks first, longer than hands-free waits
    level = SPEECH; await tick(600);
    level = 0; await tick(3000);                // a pause that ends a hands-free sentence
    level = SPEECH; await tick(8000);
    expect(recorders).toHaveLength(1);
    expect(recorders[0].state).toBe('recording');
    expect(calls('/api/voice/stt')).toHaveLength(0);
    await letGo(w);
    expect(calls('/api/voice/stt')).toHaveLength(1);
    expect(onTurn).toHaveBeenCalledTimes(1);
  });

  it('sends nothing when nothing was said', async () => {
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    fireEvent.pointerDown(w.button());
    await tick(900);
    await letGo(w);
    await tick(20000);
    expect(calls('/api/voice/stt')).toHaveLength(0);
    expect(onTurn).not.toHaveBeenCalled();
    expect(voice.status).toBe('off');
    expect(w.button().textContent).toBe('hold to talk');
  });

  it('asks nothing when the hub hears no words in the noise', async () => {
    sttText = '[silence]';
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    expect(onTurn).not.toHaveBeenCalled();
    expect(voice.status).toBe('off');
    expect(recorders).toHaveLength(1);
  });

  it('leaves it to the hub when the browser gives no level to judge silence by', async () => {
    meterState = 'suspended';
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    fireEvent.pointerDown(w.button());
    await tick(900);
    await letGo(w);
    expect(onTurn).toHaveBeenCalledTimes(1);
  });

  it('before the microphone has opened cancels the hold and hangs up', async () => {
    let grant: any;
    openMic = () => new Promise((resolve) => { grant = () => resolve({ getTracks: () => [track] }); });
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    fireEvent.pointerDown(w.button());
    await tick();
    expect(w.button().textContent).toBe('one moment…');       // it does not claim to listen yet
    await letGo(w);
    grant();
    await tick(500);
    expect(track.stop).toHaveBeenCalled();
    expect(recorders).toHaveLength(0);
    expect(voice.status).toBe('off');
  });

  it('closes the microphone and still sends when the recorder never reports its end', async () => {
    HeldRecorder.silent = true;
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    expect(track.stop).toHaveBeenCalled();
    await tick(3000);
    expect(onTurn).toHaveBeenCalledTimes(1);
  });

  it('after the longest recording has ended does not cut the answer short', async () => {
    const onTurn = vi.fn(async () => 'Two meetings.');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await tick(61000);
    expect(onTurn).toHaveBeenCalledTimes(1);
    expect(track.stop).toHaveBeenCalled();
    await letGo(w);
    expect(players[0].pause).not.toHaveBeenCalled();
    expect(voice.status).toBe('speaking');
    await act(async () => { players[0].onended(); });
    await tick(20000);
    expect(voice.status).toBe('off');
    expect(recorders).toHaveLength(1);
  });

  it('says so when the hub would not take the sentence', async () => {
    const onTurn = vi.fn(async () => { voice.refuse('Busy: not sent.'); return ''; });
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    expect(voice.status).toBe('error');
    expect(w.container.querySelector('.wl-said').textContent).toContain('Busy: not sent.');
  });
});

describe('what discards the recording', () => {
  it.each([
    ['muting', { mic: 'off' }],
    ['losing the trust status', { trusted: false }],
    ['leaving the wall', { up: false }],
  ])('%s while the button is held', async (_name, change) => {
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await w.change(change);
    await tick(20000);
    expect(calls('/api/voice/stt')).toHaveLength(0);
    expect(onTurn).not.toHaveBeenCalled();
    expect(voice.active).toBe(false);
    expect(track.stop).toHaveBeenCalled();
  });

  it.each([
    ['muting', { mic: 'off' }],
    ['losing the trust status', { trusted: false }],
    ['leaving the wall', { up: false }],
  ])('%s after release, before the words are a question', async (_name, change) => {
    let heard: any;
    sttGate = new Promise((resolve) => { heard = resolve; });
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    expect(w.button().textContent).toBe('one moment…');
    await w.change(change);
    heard();
    await tick(20000);
    expect(onTurn).not.toHaveBeenCalled();
    expect(voice.active).toBe(false);
  });

  it('leaving the wall once the question is asked lets the reply finish', async () => {
    const w = await wall({ onTurn: vi.fn(async () => 'Two meetings.') });
    await holdAndSpeak(w);
    await letGo(w);
    await w.change({ up: false });
    expect(players[0].pause).not.toHaveBeenCalled();
    expect(voice.status).toBe('speaking');
  });

  it('a touch the browser cancelled, or the talk key held while focus moves away', async () => {
    const onTurn = vi.fn();
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    fireEvent.pointerCancel(window);
    await tick(500);
    fireEvent.keyDown(w.button(), { key: ' ' });
    await tick(500);
    fireEvent.blur(w.button());
    await tick(20000);
    expect(recorders).toHaveLength(2);
    expect(voice.active).toBe(false);
    expect(calls('/api/voice/stt')).toHaveLength(0);
  });
});

describe('pressing again', () => {
  it('waits while the last sentence is still on its way to an answer', async () => {
    let answer: any;
    const onTurn = vi.fn(() => new Promise((resolve) => { answer = resolve; }));
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    fireEvent.pointerDown(w.button());
    await tick(500);
    fireEvent.pointerUp(w.button());
    expect(w.button().textContent).toBe('one moment…');
    expect(w.container.querySelector('.wl-state-word').textContent).toBe('thinking');   // nothing is read aloud yet
    expect(recorders).toHaveLength(1);
    await act(async () => { answer('Two meetings.'); });
    await tick();
    expect(players).toHaveLength(1);            // the first answer was not lost
  });

  it('does not lose the sentence when the recorder has not reported its end yet', async () => {
    HeldRecorder.silent = true;
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    fireEvent.pointerUp(w.button());
    fireEvent.pointerDown(w.button());          // before the fallback for a silent recorder
    await tick(500);
    fireEvent.pointerUp(w.button());
    expect(w.button().textContent).toBe('one moment…');
    await tick(3000);
    expect(onTurn).toHaveBeenCalledTimes(1);
    expect(recorders).toHaveLength(1);
  });

  it('cuts a reply that is playing and listens for the next sentence', async () => {
    const onTurn = vi.fn(async () => 'Two meetings.');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    sttText = 'and tomorrow';
    await holdAndSpeak(w);
    expect(players[0].pause).toHaveBeenCalled();
    // the first turn ending late must not close the new recording
    await act(async () => { players[0].onended(); });
    await tick(500);
    expect(recorders).toHaveLength(2);
    expect(recorders[1].state).toBe('recording');
    await letGo(w);
    expect(onTurn.mock.calls.map(([text]) => text)).toEqual(['what is on today', 'and tomorrow']);
  });

  /** An answer whose first sentence is read aloud while the rest is still being written. */
  async function answerStillBeingWritten(opts: any = {}) {
    let answer: any;
    const onTurn = vi.fn(() => { voice.pushSpeakDelta('You have two meetings. '); return new Promise((resolve) => { answer = resolve; }); });
    const w = await wall({ onTurn, ...opts });
    await holdAndSpeak(w);
    await letGo(w);
    return { w, onTurn, more: async (text: string) => { voice.pushSpeakDelta(text); await tick(); },
      end: async () => { await act(async () => { answer('You have two meetings. The first is at nine. Bring the plan.'); }); await tick(); } };
  }
  const word = (w: any) => w.container.querySelector('.wl-state-word').textContent;
  const foot = (w: any) => w.container.querySelector('.wl-foot-mid').textContent;
  const clipEnds = async (n: number) => { await act(async () => { players[n].onended(); }); await tick(); };

  it('silences a reply that is read aloud while the rest of it is still being written', async () => {
    const { w, onTurn, more, end } = await answerStillBeingWritten();
    await more('The first is at nine. ');
    expect(players).toHaveLength(1);
    expect(w.button().textContent).toBe('press to silence');
    expect(word(w)).toBe('speaking');

    fireEvent.pointerDown(w.button());
    await tick(500);
    expect(players[0].pause).toHaveBeenCalledTimes(1);
    expect(w.button().textContent).toBe('one moment…');       // it does not claim to listen
    expect(word(w)).toBe('thinking');
    fireEvent.pointerUp(w.button());
    await more('Bring the plan. ');
    await end();
    await tick(500);
    expect(players).toHaveLength(1);                          // neither the queued, the later nor the whole text is read
    expect(recorders).toHaveLength(1);
    expect(onTurn).toHaveBeenCalledTimes(1);
    expect(voice.status).toBe('off');                         // the turn ended, although a paused clip never reports its end

    await holdAndSpeak(w);                                    // and the button listens again
    expect(recorders).toHaveLength(2);
    expect(w.button().textContent).toBe('listening…');
  });

  it('silences the browser voice the same way', async () => {
    const synth = { speak: vi.fn(), cancel: vi.fn() };        // a voice that never reports its end
    Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: synth });
    vi.stubGlobal('SpeechSynthesisUtterance', class { constructor(public text: string) {} });
    try {
      const { w, end } = await answerStillBeingWritten({ ttsSource: 'browser' });
      expect(synth.speak).toHaveBeenCalledTimes(1);
      synth.cancel.mockClear();
      fireEvent.keyDown(w.button(), { key: ' ' });
      expect(synth.cancel).toHaveBeenCalledTimes(1);
      await end();
      expect(synth.speak).toHaveBeenCalledTimes(1);
      expect(voice.status).toBe('off');
    } finally {
      vi.unstubAllGlobals();
      delete (window as any).speechSynthesis;
    }
  });

  it.each([
    ['muted', { mic: 'off' }],
    ['without a current trust status', { trusted: false }],
  ])('silences the reply when %s, without opening the microphone', async (_name, change) => {
    const { w, end } = await answerStillBeingWritten();
    await w.change(change);
    expect(w.button().disabled).toBe(false);
    const asked = (navigator.mediaDevices.getUserMedia as any).mock.calls.length;
    fireEvent.pointerDown(w.button());
    await tick(500);
    expect(players[0].pause).toHaveBeenCalledTimes(1);
    expect(w.button().disabled).toBe(true);                   // nothing left to silence, nothing to record
    fireEvent.pointerUp(w.button());
    await end();
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(asked);
    expect(recorders).toHaveLength(1);
    expect(voice.status).toBe('off');
  });

  it('silences the last sentence of a finished reply when muted', async () => {
    const w = await wall({ onTurn: vi.fn(async () => 'Two meetings.') });
    await holdAndSpeak(w);
    await letGo(w);
    await w.change({ mic: 'off' });
    fireEvent.pointerDown(w.button());
    await tick();
    expect(players[0].pause).toHaveBeenCalledTimes(1);
    expect(recorders).toHaveLength(1);
    expect(voice.status).toBe('off');
  });

  describe('in the silence between two sentences of one answer', () => {
    it('the wall says thinking, not speaking, and speaking again with the next sentence', async () => {
      const { w, more } = await answerStillBeingWritten();
      expect(word(w)).toBe('speaking');
      expect(foot(w)).toBe('voice loop speaking');
      await clipEnds(0);
      await tick(30000);                                      // a tool runs before the answer goes on
      expect(word(w)).toBe('thinking');
      expect(foot(w)).toBe('voice loop thinking');
      expect(w.button().textContent).toBe('press to silence');
      await more('The first is at nine. ');
      expect(players).toHaveLength(2);
      expect(word(w)).toBe('speaking');
      expect(foot(w)).toBe('voice loop speaking');
    });

    it.each([
      ['and Nerva may listen', {}, 'one moment…'],
      ['and the microphone is muted', { mic: 'off' }, 'mic muted'],
      ['and there is no current trust status', { trusted: false }, 'trust status unavailable'],
    ])('a press keeps the rest from being read, %s', async (_name, change, after) => {
      const { w, onTurn, more, end } = await answerStillBeingWritten();
      await w.change(change);
      await clipEnds(0);
      await tick(30000);
      expect(w.button().textContent).toBe('press to silence');
      fireEvent.pointerDown(w.button());
      await tick(500);
      expect(w.button().textContent).toBe(after);
      fireEvent.pointerUp(w.button());
      await more('The first is at nine. ');
      await end();
      await tick(500);
      expect(players).toHaveLength(1);
      expect(recorders).toHaveLength(1);                      // it silenced; it did not record
      expect(onTurn).toHaveBeenCalledTimes(1);
      expect(voice.status).toBe('off');
    });

    it('the browser voice counts the same way', async () => {
      const said: any[] = [];
      Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: { speak: (u: any) => said.push(u), cancel: vi.fn() } });
      vi.stubGlobal('SpeechSynthesisUtterance', class { constructor(public text: string) {} });
      try {
        const { w } = await answerStillBeingWritten({ ttsSource: 'browser' });
        expect(word(w)).toBe('speaking');
        await act(async () => { said[0].onend(); });
        await tick(30000);
        expect(word(w)).toBe('thinking');
        expect(w.button().textContent).toBe('press to silence');
      } finally {
        vi.unstubAllGlobals();
        delete (window as any).speechSynthesis;
      }
    });

    it('a finished answer that arrives sentence by sentence counts the same way', async () => {
      let nextFrame: any;
      (streamTts as any).mockImplementationOnce(async (_text: any, _lang: any, play: any) => {
        await play({ audio: new Uint8Array(4) });
        await new Promise((resolve) => { nextFrame = resolve; });
        await play({ audio: new Uint8Array(4) });
        return 'streamed';
      });
      const w = await wall({ onTurn: vi.fn(async () => 'Two meetings') });
      (global.fetch as any).mockImplementation(async (url: any) => (String(url).startsWith('/tts') ? json({}, 500)   // the sentence itself fails: the whole reply is read
        : String(url).startsWith('/api/voice/stt') ? json({ text: sttText }) : json({})));
      await holdAndSpeak(w);
      await letGo(w);
      expect(word(w)).toBe('speaking');
      await clipEnds(0);
      expect(word(w)).toBe('thinking');
      await act(async () => { nextFrame(); });
      await tick();
      expect(word(w)).toBe('speaking');
      await clipEnds(1);
      expect(voice.status).toBe('off');
    });

    it('ends with the answer: afterwards there is nothing to silence, in the next turn neither', async () => {
      const { w, more, end } = await answerStillBeingWritten();
      await clipEnds(0);
      await more('The first is at nine. Bring the plan. ');
      await clipEnds(1);
      await end();
      await clipEnds(2);
      expect(players).toHaveLength(3);
      expect(voice.status).toBe('off');
      await w.change({ mic: 'off' });
      expect(w.button().textContent).toBe('mic muted');
      await w.change({});
      sttGate = new Promise(() => {});
      await holdAndSpeak(w);
      await letGo(w);
      expect(w.button().textContent).toBe('one moment…');
    });

    it('a sentence that could not be made is read again after the answer, unless it was silenced', async () => {
      const { w, more, end } = await answerStillBeingWritten();
      await clipEnds(0);
      let heard: any;
      const hub = (global.fetch as any).getMockImplementation();
      (global.fetch as any).mockImplementation(async (url: any, init: any) => {
        if (String(url) !== '/tts') return hub(url, init);
        if (!heard) { heard = () => {}; return json({}, 500); }
        await new Promise<void>((resolve) => { heard = resolve; });
        return json({});
      });
      await more('The first is at nine. ');
      await w.change({ mic: 'off' });
      await end();                                            // the rest is fetched to be read now
      expect(w.button().textContent).toBe('press to silence');
      fireEvent.pointerDown(w.button());
      heard();
      await tick(500);
      expect(players).toHaveLength(1);
      expect(voice.status).toBe('off');
    });
  });

  it('a cut clip that reports its end late does not end the word of the next reply', async () => {
    const w = await wall({ onTurn: vi.fn(async () => 'Two meetings.') });
    await holdAndSpeak(w);
    await letGo(w);
    await holdAndSpeak(w);
    await letGo(w);
    expect(players).toHaveLength(2);
    await clipEnds(0);
    expect(word(w)).toBe('speaking');
    await w.change({ mic: 'off' });
    expect(w.button().textContent).toBe('press to silence');
  });

  it('never revives a sentence that was discarded', async () => {
    let heard: any;
    sttGate = new Promise((resolve) => { heard = resolve; });
    const onTurn = vi.fn(async () => '');
    const w = await wall({ onTurn });
    await holdAndSpeak(w);
    await letGo(w);
    await act(async () => { voice.stop(); });
    sttGate = null;
    sttText = 'and tomorrow';
    await holdAndSpeak(w);
    heard();
    await tick(500);
    expect(onTurn).not.toHaveBeenCalled();
    await letGo(w);
    expect(onTurn.mock.calls.map(([text]) => text)).toEqual(['and tomorrow']);
  });
});

describe('muting while hands-free is on', () => {
  async function handsFree(opts: any) {
    const w = await wall(opts);
    await act(async () => { voice.start(); });
    await tick();
    expect(w.container.textContent).toContain('MIC · OPEN');
    return w;
  }

  it('stops the recording at once and sends nothing of it', async () => {
    const onTurn = vi.fn();
    const w = await handsFree({ onTurn });
    level = SPEECH; await tick(600);
    await w.change({ mic: 'off' });
    level = 0; await tick(20000);
    expect(calls('/api/voice/stt')).toHaveLength(0);
    expect(onTurn).not.toHaveBeenCalled();
    expect(voice.active).toBe(false);
    expect(track.stop).toHaveBeenCalled();
    expect(calls('/api/voice/mic/stop')).toHaveLength(1);
    expect(w.container.textContent).toContain('MIC · MUTED');
  });

  it('keeps the answer to what was asked, and does not listen again after it', async () => {
    const w = await handsFree({ onTurn: vi.fn(async () => 'Two meetings.') });
    level = SPEECH; await tick(600);
    level = 0; await tick(1500);
    expect(voice.status).toBe('speaking');
    await w.change({ mic: 'off' });
    expect(track.stop).toHaveBeenCalled();                 // closed while the reply still plays
    expect(players[0].pause).not.toHaveBeenCalled();
    await act(async () => { players[0].onended(); });
    await tick(20000);
    expect(recorders).toHaveLength(1);
    expect(voice.status).toBe('off');
  });

  it('a start that still waits for the permission prompt never opens the microphone', async () => {
    let grant: any;
    openMic = () => new Promise((resolve) => { grant = () => resolve({ getTracks: () => [track] }); });
    const w = await wall({ onTurn: vi.fn() });
    await act(async () => { voice.start(); });
    await tick();
    await w.change({ mic: 'off' });
    grant();
    await tick(500);
    expect(recorders).toHaveLength(0);
    expect(track.stop).toHaveBeenCalled();
    expect(calls('/api/voice/mic/stop')).toHaveLength(1);
  });
});

describe('the hub\'s lease of the microphone', () => {
  it('stays with the second hold when the first one was let go before the hub had answered', async () => {
    const answers: any[] = [];
    const base = global.fetch as any;
    global.fetch = vi.fn((url: any, init: any) => (String(url).startsWith('/api/voice/mic/arm')
      ? new Promise((resolve) => { answers.push(() => resolve(json({}))); }) : base(url, init))) as any;
    const w = await wall({ onTurn: vi.fn(async () => '') });
    fireEvent.pointerDown(w.button()); await tick();
    fireEvent.pointerUp(w.button()); await tick();
    fireEvent.pointerDown(w.button()); await tick();
    expect(answers).toHaveLength(2);
    await act(async () => { answers[0](); }); await tick();
    await act(async () => { answers[1](); }); await tick();
    expect(recorders).toHaveLength(1);
    expect(calls('/api/voice/mic/stop')).toHaveLength(0);     // the second recording runs under it
    await letGo(w);
    expect(calls('/api/voice/mic/stop')).toHaveLength(1);
  });

  it('is given back when every hold was let go before the hub had answered', async () => {
    const answers: any[] = [];
    const base = global.fetch as any;
    global.fetch = vi.fn((url: any, init: any) => (String(url).startsWith('/api/voice/mic/arm')
      ? new Promise((resolve) => { answers.push(() => resolve(json({}))); }) : base(url, init))) as any;
    const w = await wall({ onTurn: vi.fn() });
    for (let i = 0; i < 2; i++) { fireEvent.pointerDown(w.button()); await tick(); fireEvent.pointerUp(w.button()); await tick(); }
    for (const answer of answers) { await act(async () => { answer(); }); await tick(); }
    expect(calls('/api/voice/mic/stop')).toHaveLength(1);
    expect(recorders).toHaveLength(0);
  });
});

describe('talking over a hands-free reply', () => {
  it('listens again, although a paused clip never reports its end', async () => {
    const w = await wall({ onTurn: vi.fn(async () => 'Two meetings.'), barge: true });
    await act(async () => { voice.start(); });
    level = SPEECH; await tick(600);
    level = 0; await tick(1500);
    expect(voice.status).toBe('speaking');
    await tick(1000);      // this clip does not decode: the first second only teaches how loud the reply is here
    level = SPEECH; await tick(1000);
    expect(players[0].pause).toHaveBeenCalled();
    expect(recorders).toHaveLength(2);
    expect(recorders[1].state).toBe('recording');
    expect(w.container.textContent).toContain('MIC · OPEN');
  });
});
