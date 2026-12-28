/* A room for the voice tests: a microphone that hears what the page plays, a moment later and
   quieter, and a person who can talk over it. jsdom has no sound, so the browser's audio objects are
   stand-ins that move by the (fake) clock; the page's own code is the real one. */
import { vi } from 'vitest';

/** Loudness of synthetic speech at *ms*: syllables of uneven strength with pauses between phrases. */
export function speechLevel(ms: number, seed = 1): number {
  if (ms < 0) return 0;
  const wave = (n: number) => { const x = Math.sin(n * 12.9898 + seed * 78.233) * 43758.5453; return x - Math.floor(x); };
  const syllable = Math.floor(ms / 210);
  if (wave(Math.floor(ms / 1300) + 90) < 0.95 && ms % 1300 > 1060) return 0.001;
  return (0.05 + 0.12 * wave(syllable)) * (0.15 + 0.85 * Math.sin(Math.PI * ((ms % 210) + 1) / 211));
}

export class Room {
  /** How loud Nerva comes back into the microphone, as a share of what is played, and how late. */
  echo = 0.5;
  delayMs = 120;
  /** Since when a person talks (epoch ms), or null. */
  personFrom: number | null = null;
  personLevel = 0.25;
  clips: Clip[] = [];
  recorders: Recorder[] = [];
  clipMs = 8000;
  /** The browser's own voice: when each utterance started and ended. */
  utterances: Array<{ text: string; from: number; to: number; end: () => void }> = [];

  playedAt(at: number): number {
    for (const clip of this.clips) if (clip.from !== null && at >= clip.from && at < clip.to) return speechLevel(at - clip.from);
    for (const said of this.utterances) if (at >= said.from && at < said.to) return speechLevel(at - said.from);
    return 0;
  }

  heard(): number {
    const now = Date.now();
    const person = this.personFrom !== null && now >= this.personFrom ? Math.max(0.09, 1.8 * speechLevel(now - this.personFrom, 7)) * this.personLevel / 0.25 : 0;
    return Math.min(1, Math.hypot(this.echo * this.playedAt(now - this.delayMs), person, 0.003));
  }

  get playing(): Clip | undefined { return this.clips.find((clip) => clip.from !== null && Date.now() < clip.to); }

  install(): void {
    const room = this;
    const put = (name: string, value: unknown) => vi.stubGlobal(name, value);
    put('Audio', class extends Clip { constructor() { super(room); } });
    put('MediaRecorder', class extends Recorder {
      static isTypeSupported = () => true;
      constructor() { super(); room.recorders.push(this); }
    });
    put('AudioContext', class {
      state = 'running'; sampleRate = 48000;
      resume = async () => {}; close = async () => {};
      createMediaStreamSource = () => ({ connect: () => {} });
      createAnalyser = () => ({ fftSize: 2048, getByteTimeDomainData: (out: Uint8Array) => {
        const level = room.heard() * 127;
        for (let i = 0; i < out.length; i++) out[i] = 128 + Math.round(i % 2 ? level : -level);
      } });
      decodeAudioData = async () => ({ sampleRate: 1000, length: room.clipMs, getChannelData: () =>
        Float32Array.from({ length: room.clipMs }, (_, ms) => (ms % 2 ? 1 : -1) * speechLevel(ms)) });
    });
    put('SpeechSynthesisUtterance', class { onend: any; onerror: any; lang = ''; constructor(public text: string) {} });
    put('speechSynthesis', {
      speak: (u: any) => {
        const said = { text: u.text, from: Date.now(), to: Date.now() + room.clipMs, end: () => {} };
        const timer = setTimeout(() => u.onend(), room.clipMs);
        said.end = () => { clearTimeout(timer); said.to = Math.min(said.to, Date.now()); };
        room.utterances.push(said);
      },
      cancel: () => { for (const said of room.utterances) said.end(); },
    });
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true,
      value: { getUserMedia: async () => ({ getTracks: () => [{ stop: () => {} }] }) } });
    URL.createObjectURL = () => 'blob:clip';
    URL.revokeObjectURL = () => {};
  }
}

export class Clip {
  onended: any = null; onerror: any = null;
  from: number | null = null; to = 0;
  private timer: any = null;
  constructor(private room: Room) { room.clips.push(this); }
  get currentTime(): number { return this.from === null ? 0 : (Math.min(Date.now(), this.to) - this.from) / 1000; }
  play(): Promise<void> {
    this.from = Date.now(); this.to = this.from + this.room.clipMs;
    this.timer = setTimeout(() => this.onended?.(), this.room.clipMs);
    return Promise.resolve();
  }
  pause(): void { clearTimeout(this.timer); this.to = Math.min(this.to, Date.now()); }
}

/** Records the stretch of time it ran, so a test can say what a recording holds. */
export class Recorder {
  state = 'inactive'; ondataavailable: any = null; onstop: any = null; onerror: any = null;
  from = 0; to = 0;
  start(): void { this.state = 'recording'; this.from = Date.now(); }
  stop(): void {
    if (this.state === 'inactive') return;
    this.state = 'inactive'; this.to = Date.now();
    const words = `${this.from}-${this.to} `;
    queueMicrotask(() => {
      this.ondataavailable?.({ data: new Blob([words.repeat(200)], { type: 'audio/webm' }) });
      this.onstop?.();
    });
  }
}
