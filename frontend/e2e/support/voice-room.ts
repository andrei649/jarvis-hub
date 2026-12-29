/* The room of the voice trial: a loudspeaker, a microphone that hears it, and a person.

   In the page (the default) what the page plays is taken from its own audio elements, delayed and made
   quieter as air and a wall do, and mixed with the person into the stream that getUserMedia returns.
   Everything after that is the browser's real path: its audio elements, analyser and recorder.
   With NERVA_VOICE_ROOM=pulse the browser plays into a PulseAudio sink and records what that sink played,
   so the sound really leaves the browser and comes back through a recording device. */
import { execFileSync, spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import type { Page } from '@playwright/test';

const RATE = 22_050;
export const PULSE = process.env.NERVA_VOICE_ROOM === 'pulse';

/** Sound like speech, made here: a voice with overtones in syllables of uneven strength. *mark* starts it
    with a clear tone, so that a recording can be asked whether it holds the beginning. */
export function voiceWav(seconds: number, pitch: number, loudness: number, { mark = false, seed = 1 } = {}): Buffer {
  const count = Math.round(seconds * RATE), data = Buffer.alloc(44 + 2 * count);
  data.write('RIFF', 0); data.writeUInt32LE(36 + 2 * count, 4); data.write('WAVEfmt ', 8);
  data.writeUInt32LE(16, 16); data.writeUInt16LE(1, 20); data.writeUInt16LE(1, 22);
  data.writeUInt32LE(RATE, 24); data.writeUInt32LE(2 * RATE, 28); data.writeUInt16LE(2, 32); data.writeUInt16LE(16, 34);
  data.write('data', 36); data.writeUInt32LE(2 * count, 40);
  const wave = (n: number) => { const x = Math.sin(n * 12.9898 + seed * 78.233) * 43758.5453; return x - Math.floor(x); };
  for (let i = 0; i < count; i++) {
    const t = i / RATE, syllable = Math.floor(t / 0.21), within = (t % 0.21) / 0.21;
    let value: number;
    if (mark && t < 0.25) value = Math.sin(2 * Math.PI * MARK_HZ * t);
    else {
      const strength = (0.35 + 0.65 * wave(syllable)) * (0.1 + 0.9 * Math.sin(Math.PI * within));
      const phase = 2 * Math.PI * pitch * t * (1 + 0.02 * Math.sin(5 * t));
      value = strength * (Math.sin(phase) + 0.6 * Math.sin(2 * phase) + 0.4 * Math.sin(3 * phase) + 0.3 * Math.sin(5 * phase)) / 1.6;
    }
    data.writeInt16LE(Math.round(32_000 * Math.max(-1, Math.min(1, loudness * value))), 44 + 2 * i);
  }
  return data;
}
export const MARK_HZ = 1000;

/** `person` says when the sound began (epoch, ms). */
export type Room = { person(wav: Buffer): Promise<number>; close(): void };

export async function furnish(page: Page, { echo = 0.5, delay = 0.12 } = {}): Promise<Room> {
  if (PULSE) return pulseRoom(page);
  await page.addInitScript(({ echo, delay }) => {
    const w = window as any;
    let room: any = null;
    const build = () => {
      if (room) return room;
      const ac = new AudioContext(), microphone = ac.createMediaStreamDestination();
      const air = ac.createDelay(1), wall = ac.createGain();
      air.delayTime.value = delay; wall.gain.value = echo;
      air.connect(wall); wall.connect(microphone);
      // a room is never quite silent
      const noise = ac.createBufferSource(), hiss = ac.createBuffer(1, ac.sampleRate, ac.sampleRate);
      hiss.getChannelData(0).forEach((_, i, all) => { all[i] = (Math.random() - 0.5) * 0.004; });
      noise.buffer = hiss; noise.loop = true; noise.connect(microphone); noise.start();
      return room = { ac, microphone, air };
    };
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (this: any) {
      const { ac, air } = build();
      const started = play.call(this);
      void started.then(() => ac.createMediaStreamSource(this.captureStream()).connect(air), () => {});
      return started;
    };
    // The page's own tones come out of the same loudspeaker, so the microphone hears them as well.
    w.__tones = [];
    const begin = OscillatorNode.prototype.start, end = OscillatorNode.prototype.stop;
    OscillatorNode.prototype.start = function (this: any, at = 0) { this.__at = at; return begin.call(this, at); };
    OscillatorNode.prototype.stop = function (this: any, at = 0) {
      const { ac, air } = build(), hz = this.frequency.value;
      if (this.context !== ac) {
        const from = ac.currentTime + Math.max(0, this.__at - this.context.currentTime), copy = ac.createOscillator(), loud = ac.createGain();
        w.__tones.push({ hz, at: Date.now(), ms: Math.round(1000 * (at - this.__at)) });
        copy.frequency.value = hz; loud.gain.value = 0.12;
        copy.connect(loud); loud.connect(air);
        copy.start(from); copy.stop(from + at - this.__at);
      }
      return end.call(this, at);
    };
    navigator.mediaDevices.getUserMedia = async () => new MediaStream(build().microphone.stream.getAudioTracks().map((track: MediaStreamTrack) => track.clone()));
    w.__person = async (bytes: number[]) => {
      const { ac, microphone } = build();
      const voice = ac.createBufferSource();
      voice.buffer = await ac.decodeAudioData(new Uint8Array(bytes).buffer);
      voice.connect(microphone); voice.start();
      return Date.now();
    };
  }, { echo, delay });
  return { person: (wav) => page.evaluate((bytes) => (window as any).__person(bytes), [...wav]), close: () => {} };
}

async function pulseRoom(page: Page): Promise<Room> {
  const folder = mkdtempSync(path.join(tmpdir(), 'nerva-voice-room-'));
  const pactl = (...args: string[]) => execFileSync('pactl', args, { encoding: 'utf8' }).trim();
  const sink = pactl('load-module', 'module-null-sink', 'sink_name=nerva_room', 'rate=48000');
  pactl('set-default-sink', 'nerva_room');
  // Chromium offers no monitor as a microphone, so the monitor becomes a recording device of its own.
  const microphone = pactl('load-module', 'module-remap-source', 'master=nerva_room.monitor', 'source_name=nerva_microphone');
  pactl('set-default-source', 'nerva_microphone');
  // The trial is about a microphone without any help from the browser.
  await page.addInitScript(() => {
    const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = () => open({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
  });
  let spoken = 0;
  return {
    person: async (wav) => {
      const file = path.join(folder, `person-${spoken++}.wav`);
      writeFileSync(file, wav);
      spawn('paplay', ['--device=nerva_room', '--latency-msec=30', file], { stdio: 'ignore' });
      return Date.now();
    },
    close: () => { pactl('unload-module', microphone); pactl('unload-module', sink); rmSync(folder, { recursive: true, force: true }); },
  };
}
