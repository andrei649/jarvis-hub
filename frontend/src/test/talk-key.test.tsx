/* H532, T-0.24: one talk key on every page of the HUD. The real App with its real voice hook; the browser's
   sound (support/voice-room.ts) and the hub are stand-ins, and the clock is the test's. */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import React from 'react';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../mesh', () => ({ NeuralMesh: () => null, isExecutingAgent: () => false }));
const hub = vi.hoisted(() => ({ data: {} as any, commit: null as null | ((data: any) => void) }));
vi.mock('../api/loaders', () => ({ loadJarvisData: async () => hub.data, createLatestRefreshRunner: ({ commitData }: any) => {
  hub.commit = commitData;
  return { refresh: async () => { commitData(hub.data); }, stop: () => {} };
} }));
vi.mock('../api/live', () => ({ PREVIEW_MODE_LIVE_KEYS: {}, useLiveModes: () => ({ live: {} }) }));
vi.mock('../analytics', () => ({ initAnalytics: () => {}, trackPageview: () => {} }));

import App from '../app';
import { ACTIONS, normalizeChord, publishDefault, STORAGE_KEY } from '../shortcuts';
import { resetPolling } from '../signals/poll';
import cases from './voice-control-cases.json';
import { Room } from './support/voice-room';

let room: Room;
let heard: { text: string; stop?: boolean };
let recordings: number;
let asked: string[];
let config: any;

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const KEY = { key: 'M', code: 'KeyM', ctrlKey: true, shiftKey: true };
const down = (init: any = {}, at: any = document.body) => fireEvent.keyDown(at, { ...KEY, ...init });
const up = (init: any = {}, at: any = document.body) => fireEvent.keyUp(at, { ...KEY, ...init });
const note = () => document.querySelector('[data-talk-note]')?.textContent;
const listens = () => room.recorders.some((recorder) => recorder.state !== 'inactive');
const speak = async (ms = 900) => { room.personFrom = Date.now(); await tick(ms); room.personFrom = null; };

async function open(path = '/v2/trust', trust: any = { mic: 'on' }, sources: any = { trust: true, tasks: false }, floating = false) {
  history.replaceState(null, '', path);
  hub.data = { trust, sources };
  render(<App floating={floating} />);
  await tick(300);
  if (hub.commit) await act(async () => { hub.commit!(hub.data); });
  await tick(50);
}
const setTrust = async (trust: any, sources = hub.data.sources) => { hub.data = { trust, sources }; await act(async () => { hub.commit!(hub.data); }); await tick(20); };

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000, shouldAdvanceTime: false });
  HTMLDialogElement.prototype.showModal ||= function (this: any) { this.setAttribute('open', ''); };
  HTMLDialogElement.prototype.close ||= function (this: any) { this.removeAttribute('open'); };
  localStorage.clear(); sessionStorage.clear(); resetPolling();
  localStorage.setItem('hud.seen', '1'); localStorage.setItem('hud.firstrun.dismissed', '1');
  room = new Room(); room.install(); room.echo = 0; room.clipMs = 500;
  heard = { text: 'what is on today' }; recordings = 0; asked = []; config = cases.defaults;
  vi.stubGlobal('fetch', vi.fn(async (url: any, init: any) => {
    const path = String(url);
    if (path.includes('/api/voice/stt')) { recordings++; return json(heard); }
    if (path.endsWith('/api/voice/config')) return json(config);
    if (path.endsWith('/api/voice/capabilities')) return json({ stt: true, tts: true });
    if (path.includes('/api/voice/mic')) return json({ ok: true });
    if (path.endsWith('/chat/stream')) {
      asked.push(JSON.parse(init.body).message);
      return new Response(`data: ${JSON.stringify({ type: 'end', agent: 'jarvis', text: 'Two meetings.', session_id: 's', session_instance: 'i' })}\n\n`,
        { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path.endsWith('/tts')) return { ok: true, status: 200, blob: async () => new Blob(['clip'], { type: 'audio/mpeg' }) };
    return json({ error: 'not initialized' }, 503);
  }));
});
afterEach(() => { cleanup(); publishDefault('voice.talk', cases.defaults.talk_key); resetPolling(); vi.useRealTimers(); vi.unstubAllGlobals(); hub.commit = null; history.replaceState(null, '', '/'); });

describe('the talk key', () => {
  it('held on the Trust page and let go posts one recording and sends its text once', async () => {
    await open();
    expect(document.querySelector('[data-composer]')).toBeNull();
    expect(down()).toBe(false);                             // the page's own key, not the browser's
    await tick(100);
    for (let i = 0; i < 10; i++) { down({ repeat: true }); await tick(50); }
    expect(note()).toBe('Listening. Let go to send, Esc throws it away.');
    await speak(2000);
    await tick(3000);                                       // a pause does not end it, the hand does
    expect(recordings).toBe(0);
    up();
    await tick(1000);
    expect(recordings).toBe(1);
    expect(asked).toEqual(['what is on today']);
    await tick(20_000);
    expect(recordings).toBe(1); expect(asked).toHaveLength(1);
    expect(listens()).toBe(false);
    expect(room.clips).toHaveLength(1);                     // and the answer was said
  });

  it.each(['/v2', '/v2/glance', '/v2/console/voice-commands'])('works on %s', async (path) => {
    await open(path);
    down(); await tick(500); await speak(); up(); await tick(500);
    expect(asked).toEqual(['what is on today']);
  });

  it('works in the floating window of the desktop app, and says there what it does', async () => {
    await open('/v2/chat', undefined, undefined, true);
    down(); await tick(500);
    expect(note()).toBe('Listening. Let go to send, Esc throws it away.');
    await speak(); up(); await tick(500);
    expect(asked).toEqual(['what is on today']);
    await tick(3000);
    down(); await tick(500); await speak();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(note()).toBe('Thrown away. Nothing was sent.');
    up(); await tick(1000);
    expect([recordings, asked.length]).toEqual([1, 1]);
  });

  it('muted says so in the floating window too, and posts nothing', async () => {
    await open('/v2/chat', { mic: 'off' }, undefined, true);
    down(); await tick(500);
    expect(note()).toBe('The microphone is muted. Unmute Nerva to talk.');
    await speak(); up(); await tick(1000);
    expect([recordings, asked.length, room.recorders.length]).toEqual([0, 0, 0]);
  });

  it('muted says so, posts nothing and opens nothing', async () => {
    await open('/v2/trust', { mic: 'off' });
    down(); await tick(500);
    expect(note()).toBe('The microphone is muted. Unmute Nerva to talk.');
    await speak(); up(); await tick(1000);
    expect([recordings, asked.length, room.recorders.length]).toEqual([0, 0, 0]);
  });

  it.each([
    ['Escape', () => fireEvent.keyDown(document.body, { key: 'Escape' })],
    ['a window that loses the focus', () => fireEvent.blur(window)],
  ])('%s throws the recording away', async (_what, happens) => {
    await open();
    down(); await tick(500); await speak();
    await act(async () => { happens(); });
    expect(note()).toBe('Thrown away. Nothing was sent.');
    expect(listens()).toBe(false);
    up(); await tick(2000);
    expect([recordings, asked.length]).toEqual([0, 0]);
  });

  it('Escape right after letting go still throws it away, until the words are a question', async () => {
    let understood = (_: any) => {};
    const answers = vi.mocked(global.fetch).getMockImplementation()!;
    vi.mocked(global.fetch).mockImplementation(((url: any, init: any) => String(url).includes('/api/voice/stt')
      ? new Promise((done) => { understood = done; }) : answers(url, init)) as any);
    await open();
    down(); await tick(500); await speak(); up(); await tick(300);
    expect(note()).toBe('Working out what you said…');
    fireEvent.keyDown(document.body, { key: 'Escape' });
    await act(async () => { understood(json(heard)); });
    await tick(500);
    expect(asked).toEqual([]);
    expect(note()).toBe('Thrown away. Nothing was sent.');
  });

  it('Escape is the page\'s again once that is over: it does not end a conversation that the button began', async () => {
    await open('/v2');
    down(); await tick(500); await speak(); up(); await tick(3000);
    expect(asked).toHaveLength(1);
    let understood = (_: any) => {};
    const answers = vi.mocked(global.fetch).getMockImplementation()!;
    vi.mocked(global.fetch).mockImplementation(((url: any, init: any) => String(url).includes('/api/voice/stt')
      ? new Promise((done) => { understood = done; }) : answers(url, init)) as any);
    await act(async () => { fireEvent.click(document.querySelector('.n-composer__voice')!); });
    await tick(400); await speak(); await tick(1500);
    expect(fireEvent.keyDown(document.body, { key: 'Escape' })).toBe(true);
    await act(async () => { understood(json({ text: 'and tomorrow' })); });
    await tick(500);
    expect(asked).toEqual(['what is on today', 'and tomorrow']);
  });

  it('muting while it is held throws the recording away', async () => {
    await open();
    down(); await tick(500); await speak();
    await setTrust({ mic: 'off' });
    up(); await tick(1000);
    expect([recordings, asked.length, listens()]).toEqual([0, 0, false]);
  });

  it('let go without a word sends nothing and says so', async () => {
    await open();
    down(); await tick(1500); up(); await tick(500);
    expect([recordings, asked.length]).toEqual([0, 0]);
    expect(note()).toBe('Nothing was heard, so nothing was sent.');
    await tick(8000);
    expect(note()).toBe('');
  });

  it('says when a recording could not begin or ended by itself, though it is still held', async () => {
    await open();
    const Works = window.MediaRecorder;
    vi.stubGlobal('MediaRecorder', class { static isTypeSupported = () => true; constructor() { throw new Error('the device is gone'); } });
    down(); await tick(1000);
    expect(note()).toBe('Nothing was heard, so nothing was sent.');
    up(); await tick(500);
    vi.stubGlobal('MediaRecorder', Works);
    down(); await tick(500); await speak(3000); await tick(60_000);
    expect(asked).toEqual(['what is on today']);            // a minute is the longest; what was said is asked
    expect(listens()).toBe(false);
    up(); await tick(3000);
    expect(asked).toHaveLength(1);
  });

  it('held over hands-free listening takes that one sentence, and the listening ends with it', async () => {
    await open();
    down(); await tick(100); up(); await tick(1000);
    down(); await tick(800);
    expect(note()).toBe('Listening. Let go to send, Esc throws it away.');
    await speak(); up(); await tick(3000);
    expect(asked).toEqual(['what is on today']);
    expect(listens()).toBe(false);
  });

  it('does nothing while a person types, and types as it always did', async () => {
    await open('/v2');
    const field = document.querySelector('[data-composer]') as HTMLElement;
    expect(down({}, field)).toBe(true);
    await tick(600); up({}, field); await tick(500);
    expect(room.recorders).toHaveLength(0);
  });

  it('ends when any key of the chord is let go: a Mac reports no key-up of a letter while Cmd is down', async () => {
    await open();
    down({ ctrlKey: false, metaKey: true }); await tick(500); await speak();
    fireEvent.keyUp(document.body, { key: 'Meta', code: 'MetaLeft' });
    await tick(500);
    expect(asked).toEqual(['what is on today']);
  });

  it.each([
    ['', { mic: 'on' }, ['what is on today']],
    [', muted', { mic: 'off' }, []],
  ])('let go in any order starts nothing else: the letter that still repeats is not the key of Cinema%s', async (_how, trust, sent) => {
    await open('/v2/trust', trust);
    down(); await tick(500); await speak();
    fireEvent.keyUp(document.body, { key: 'Control', code: 'ControlLeft', shiftKey: true });
    for (let i = 0; i < 3; i++) { down({ ctrlKey: false, repeat: true }); await tick(30); }
    fireEvent.keyUp(document.body, { key: 'Shift', code: 'ShiftLeft' });
    down({ key: 'm', ctrlKey: false, shiftKey: false, repeat: true });
    up({ key: 'm', ctrlKey: false, shiftKey: false });
    await tick(500);
    expect(document.querySelector('.cinema')).toBeNull();
    expect(asked).toEqual(sent);
    down({ key: 'm', ctrlKey: false, shiftKey: false });       // pressed anew it is
    await tick(100);
    expect(document.querySelector('.cinema')).not.toBeNull();
  });

  it('pressed shortly switches the conversation on and off, and a stop phrase ends it too', async () => {
    await open();
    down(); await tick(100); up(); await tick(400);
    expect(note()).toBe('Listening. Press Ctrl+Shift+M again to end.');
    await speak(); await tick(3000);
    expect(asked).toEqual(['what is on today']);
    await tick(1500);
    expect(listens()).toBe(true);                           // it listens again after the answer
    down(); await tick(100); up(); await tick(100);
    expect(listens()).toBe(false);
    await speak(); await tick(3000);
    expect(asked).toHaveLength(1);

    heard = { text: 'Stop.', stop: true };
    down(); await tick(100); up(); await tick(400);
    await speak(); await tick(1500);
    expect([asked.length, listens()]).toEqual([1, false]);
    expect(note()).toBe('You said stop: the voice conversation is over.');
  });

  it('is the one the owner set on the hub, and this browser may take another in the panel', async () => {
    config = { ...cases.defaults, talk_key: 'f8' };
    await open();
    down(); await tick(500); up(); await tick(100);
    expect(room.recorders).toHaveLength(0);
    const F8 = { key: 'F8', code: 'F8', ctrlKey: false, shiftKey: false };
    down(F8); await tick(500); await speak(); up(F8); await tick(500);
    expect(asked).toEqual(['what is on today']);
    await tick(3000);

    fireEvent.keyDown(document.body, { key: '/', ctrlKey: true });
    const panel = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
    const row = panel.querySelector('[data-action="voice.talk"]') as HTMLElement;
    expect(row.textContent).toContain('F8'.toLowerCase());
    down(F8); await tick(500);                              // the open panel owns the keyboard
    expect(room.recorders).toHaveLength(1);
    up(F8);
    fireEvent.click(within(row).getByRole('button', { name: /^Rebind/ }));
    fireEvent.keyDown(document.body, { key: 'y', altKey: true });
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY)!)).toEqual({ 'voice.talk': 'alt+y' });
    fireEvent.keyDown(document.body, { key: 'Escape' });
    const Y = { key: 'y', code: 'KeyY', ctrlKey: false, shiftKey: false, altKey: true };
    down(Y); await tick(500); await speak(); up(Y); await tick(500);
    expect(asked).toHaveLength(2);
  });

  it('left empty by the owner is no key', async () => {
    config = { ...cases.defaults, talk_key: '' };
    await open();
    down(); await tick(500); up(); await tick(100);
    expect(room.recorders).toHaveLength(0);
  });

  it('that is a bare Space presses the button that has the focus', async () => {
    config = { ...cases.defaults, talk_key: 'space' };
    await open();
    const SPACE = { key: ' ', code: 'Space', ctrlKey: false, shiftKey: false };
    const button = document.querySelector('button') as HTMLElement;
    expect(down(SPACE, button)).toBe(true);
    up(SPACE, button); await tick(100);
    expect(room.recorders).toHaveLength(0);
    down(SPACE); await tick(500); await speak(); up(SPACE); await tick(500);
    expect(asked).toEqual(['what is on today']);
  });

  it('records nothing while the last question waits for its answer, and says so', async () => {
    await open();
    const answers = vi.mocked(global.fetch).getMockImplementation()!;
    vi.mocked(global.fetch).mockImplementation(((url: any, init: any) => String(url).endsWith('/chat/stream')
      ? (asked.push(JSON.parse(init.body).message), new Promise(() => {})) : answers(url, init)) as any);
    down(); await tick(500); await speak(); up(); await tick(500);
    down(); await tick(500);
    expect(note()).toBe('One moment: your last question is not answered yet.');
    await speak(); up(); await tick(500);
    expect([recordings, asked.length]).toEqual([1, 1]);
  });
});

it('no key of the page is as shipped the one that the desktop app takes from every program for Quick Entry', () => {
  // The system gives a global hotkey to the program that registered it, and the page in front never hears of it.
  const shell = readFileSync(resolve(process.cwd(), '../desktop/src-tauri/src/hotkey.rs'), 'utf8');
  const quickEntry = normalizeChord(/pub const DEFAULT: &str = "([^"]+)";/.exec(shell)![1].replace('CommandOrControl', 'mod').replace(/Control|Super/, 'mod'));
  expect(quickEntry).toMatch(/^mod\+/);
  expect(ACTIONS.filter((action) => action.chord === quickEntry).map((action) => action.id)).toEqual([]);
  expect(cases.defaults.talk_key).not.toBe(quickEntry);        // what the hub gives every client (tests/test_h532_voice_control.py)
});

it('"stop" over an answer that may be written to its end stops the hub from writing it', async () => {
  localStorage.setItem('hud.voice', JSON.stringify({ talkOver: 'quiet', lang: 'en' }));
  const answers = vi.mocked(global.fetch).getMockImplementation()!;
  const stops: any[] = [];
  vi.mocked(global.fetch).mockImplementation(((url: any, init: any) => {
    if (String(url).endsWith('/chat/interrupt')) { stops.push(JSON.parse(init.body)); return Promise.resolve(json({ ok: true, stopped: 1 })); }
    if (!String(url).endsWith('/chat/stream')) return answers(url, init);
    asked.push(JSON.parse(init.body).message);
    return Promise.resolve(new Response(new ReadableStream({ start(out) {
      for (const event of [{ type: 'start', agent: 'jarvis' }, { type: 'token', text: 'The harbour opened in nineteen hundred and nine. It grew for' }])
        out.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
    } }), { headers: { 'Content-Type': 'text/event-stream' } }));
  }) as any);
  room.clipMs = 8000;
  await open();
  down(); await tick(100); up(); await tick(400);
  await speak(); await tick(4000);
  expect(room.playing).toBeDefined();
  heard = { text: 'Gata.', stop: true };
  await speak(1200);
  expect(room.playing).toBeUndefined();
  expect(stops).toEqual([]);                                // talking over it alone lets it be written on
  await tick(1600);
  expect(stops).toHaveLength(1);
  expect([asked, listens()]).toEqual([['what is on today'], false]);
});

it('the voice settings switch the tones off for this browser', async () => {
  await open('/v2');
  fireEvent.click(document.querySelector('[title="voice settings"]')!);
  const row = screen.getByText('TONES').parentElement!;
  expect(screen.getByText(/say only .*“gata”.* to end the conversation/)).toBeTruthy();
  fireEvent.click(within(row).getByRole('button', { name: 'OFF', hidden: true }));
  expect(JSON.parse(localStorage.getItem('hud.voice')!).cues).toBe('off');
  down(); await tick(1000); up(); await tick(500);
  expect(room.notes).toEqual([]);
});

describe('on the briefing wall', () => {
  const wall = async (trust?: any, sources?: any) => {
    await open('/v2/trust', trust, sources);
    fireEvent.keyDown(document.body, { key: 'm' });
    fireEvent.keyDown(document.body, { key: 'b' });
    await tick(100);
    expect(document.querySelector('.wall')).not.toBeNull();
  };

  it('the same key talks, and Escape throws the recording away without leaving the wall', async () => {
    await wall();
    down(); await tick(500); await speak(); up(); await tick(500);
    expect(asked).toEqual(['what is on today']);
    expect(note()).not.toContain('what is on today');       // the screen faces a room
    await tick(3000);
    down(); await tick(500); await speak();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    up(); await tick(500);
    expect([recordings, document.querySelector('.wall') !== null]).toEqual([1, true]);
  });

  it('it stays closed without a current status of the microphone, as the button there does', async () => {
    await wall({ mic: 'on' }, { trust: false, tasks: false });
    down(); await tick(500); await speak(); up(); await tick(500);
    expect([recordings, room.recorders.length]).toEqual([0, 0]);
    expect(note()).toBe('No current status of the microphone, so it stays closed.');
  });

  it('it closes when that status is lost while the key is held', async () => {
    await wall();
    down(); await tick(500); await speak();
    await setTrust({ mic: 'on' }, { trust: false, tasks: false });
    expect(listens()).toBe(false);
    up(); await tick(500);
    expect([recordings, asked.length]).toEqual([0, 0]);
  });
});
