/* H533 — a page that waits for the wake word lets its own hub listen, so what the microphone hears goes nowhere
   else. The sound goes to POST /api/voice/wake/feed as 16-bit samples at 16 kHz, a quarter of a second at a time and
   one request after the other. The hub answers with the wake word once it was said, and with what was said after it
   once that is over. The microphone lease must be armed first (mic-lease.ts); a hub that ended it says so here. */
import { appUrl } from './base-path';
import { getToken } from './api/client';
import { micClientId } from './mic-lease';

export const FEED = '/api/voice/wake/feed';
export const RATE = 16_000;
/** What is sent at a time, and the most that waits when the hub is slow: older sound is dropped. */
export const PIECE = RATE / 4;
export const WAITING = RATE * 2;

export type WakeEnd = { word: string; said: string } | { error: string };

/** *samples* (-1 to 1) at *rate* as 16-bit samples at 16 kHz: each is the mean of the ones it stands for. */
export function toHubSound(samples: Float32Array, rate: number): Int16Array {
  const step = rate / RATE;
  const out = new Int16Array(Math.floor(samples.length / step));
  for (let i = 0; i < out.length; i++) {
    const from = Math.floor(i * step), to = Math.max(from + 1, Math.min(samples.length, Math.floor((i + 1) * step)));
    let sum = 0;
    for (let at = from; at < to; at++) sum += samples[at];
    out[i] = Math.max(-32768, Math.min(32767, Math.round((sum / (to - from)) * 32767)));
  }
  return out;
}

/** Listen on *stream* until the wake word, a refusal, or the returned stop. *onEnd* is called once, never after stop. */
export function listenThroughHub(stream: MediaStream, onEnd: (end: WakeEnd) => void): () => void {
  const AC = window.AudioContext || (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  const context = new AC();
  const source = context.createMediaStreamSource(stream);
  const tap = context.createScriptProcessor(4096, 1, 1);
  let over = false, sending = false, waiting = new Int16Array(0), failures = 0;
  const stop = () => {
    if (over) return;
    over = true;
    tap.onaudioprocess = null;
    try { source.disconnect(); tap.disconnect(); } catch { /* already apart */ }
    void context.close().catch(() => {});
    stream.getTracks().forEach((track) => track.stop());
  };
  const end = (what: WakeEnd) => { if (!over) { stop(); onEnd(what); } };
  const send = async () => {
    if (sending || over || waiting.length < PIECE) return;
    sending = true;
    const piece = waiting.slice(0, RATE); waiting = waiting.slice(piece.length);
    try {
      const token = getToken();
      const res = await fetch(appUrl(`${FEED}?client=${encodeURIComponent(micClientId())}`), {
        method: 'POST', body: piece, headers: { 'Content-Type': 'application/octet-stream', ...(token ? { 'X-User-Token': token } : {}) },
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 409) { end({ error: 'The microphone was stopped from another place.' }); return; }
      if (!res.ok) throw new Error(String(body?.detail || res.status));
      failures = 0;
      if (typeof body?.heard === 'string' && typeof body.said === 'string') end({ word: body.heard, said: body.said });
    } catch {
      if (++failures >= 20) end({ error: 'The hub does not answer, so nobody listens for the wake word.' });
    } finally { sending = false; }
    if (!over) void send();
  };
  tap.onaudioprocess = (event: AudioProcessingEvent) => {
    if (over) return;
    const more = toHubSound(event.inputBuffer.getChannelData(0), context.sampleRate);
    const all = new Int16Array(waiting.length + more.length);
    all.set(waiting); all.set(more, waiting.length);
    waiting = all.length > WAITING ? all.slice(all.length - WAITING) : all;
    void send();
  };
  source.connect(tap);
  tap.connect(context.destination);       // a tap that leads nowhere is not run; it writes silence
  return stop;
}
