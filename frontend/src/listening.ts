/* H222 — whether Nerva is listening, shown where it is seen while the page is hidden or
   unfocused: in the desktop shell's tray, and in front of the page's title, which a browser
   writes on the tab and in the list of windows. The hub's state (its voice pipeline and
   satellites) comes from GET /api/voice/listening/stream, read with the HUD's own token
   (EventSource cannot send one), else from polling GET /api/voice/listening; this
   window's own mic counts as listening. Read-only: nothing here opens or closes a mic. On
   the hub's own computer the hub shows a sign itself, with no page open (voice/cue.py). */
import { useEffect, useState } from 'react';
import { apiFetchOnce, apiGet } from './api/client';
import { appUrl } from './base-path';
import { hasDesktopBridge, setDesktopListening } from './desktop';
import { gatewayChannel } from './gateway';
import { titleMicrophone } from './hud-routing';
import { useAppearanceContext } from './theme/appearance-context';

export const LISTENING_STATES = ['off', 'armed', 'listening', 'thinking', 'speaking'] as const;
export type Listening = typeof LISTENING_STATES[number];
/** Loudest first: an open mic outranks everything else. */
const ORDER: Listening[] = ['listening', 'armed', 'thinking', 'speaking', 'off'];
export const POLL_MS = 5000;

/** The hub's payload (or a stream frame) as a state; anything malformed is "off". */
export function readListening(raw: unknown): Listening {
  const state = raw && typeof raw === 'object' ? (raw as any).state : undefined;
  return (LISTENING_STATES as readonly unknown[]).includes(state) ? (state as Listening) : 'off';
}

export function loudest(...states: Listening[]): Listening {
  return ORDER.find((s) => states.includes(s)) || 'off';
}

/** Follow the hub's listening state until the returned stop is called: the stream while
 *  it lasts, else a poll every POLL_MS, with a try for the stream before each. */
export function followListening(onState: (s: Listening) => void, stream = true): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const ctrl = new AbortController();
  const poll = () => {
    if (stopped) return;
    apiGet('/api/voice/listening')
      .then((raw) => { if (!stopped) onState(readListening(raw)); })
      .catch(() => { /* hub down or refused: keep the last state */ })
      .finally(() => { if (!stopped) timer = setTimeout(stream ? follow : poll, POLL_MS); });
  };
  const follow = async () => {
    try {
      const res = await apiFetchOnce('/api/voice/listening/stream', { accept: 'text/event-stream', signal: ctrl.signal });
      if (!res.ok || !res.body) throw new Error(`listening stream -> ${res.status}`);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (value) buf += dec.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() || '';
        for (const line of lines) {
          const text = line.trim();
          if (!text.startsWith('data:')) continue;
          try {
            const frame = JSON.parse(text.slice(5));
            if (!stopped && frame && frame.type === 'listening') onState(readListening(frame));
          } catch { /* malformed frame — ignore */ }
        }
        if (done) break;
      }
    } catch { /* no stream: poll instead */ }
    poll();
  };
  if (stream) void follow(); else poll();
  return () => { stopped = true; ctrl.abort(); if (timer) clearTimeout(timer); };
}

/** The same for a browser, where every page of a hub shares the few connections to it: one page
 *  follows and tells the others, and when it is closed another takes over. Where they cannot agree
 *  (plain http from another computer) each polls: a stream for each would use the connections up. */
export function followListeningTogether(onState: (s: Listening) => void): () => void {
  if (typeof BroadcastChannel === 'undefined' || !navigator.locks) return followListening(onState, false);
  const name = gatewayChannel(appUrl('/api/voice/listening'));
  const channel = new BroadcastChannel(name);
  const gone = new AbortController();
  let last: Listening | null = null;
  let letGo: (() => void) | null = null;
  channel.onmessage = ({ data }) => {
    if (data?.ask === true) { if (letGo && last) channel.postMessage({ state: last }); return; }
    onState(readListening(data));
  };
  channel.postMessage({ ask: true });
  navigator.locks.request(name, { signal: gone.signal }, () => new Promise<void>((done) => {
    const stop = followListening((state) => { last = state; onState(state); channel.postMessage({ state }); });
    letGo = () => { stop(); done(); };
  })).catch(() => { /* closed while it waited for its turn */ });
  return () => { gone.abort(); letGo?.(); channel.close(); };
}

/** The state this window shows: the hub's, or its own microphone's (`waiting`: open for the wake word). */
export function useListeningIndicator(demo: boolean, ownMic: boolean, waiting = false): Listening {
  const [hub, setHub] = useState<Listening>('off');
  const appearance = useAppearanceContext();
  const lang = appearance?.preferences.lang;
  const desktop = hasDesktopBridge();
  useEffect(() => {
    if (demo) { setHub('off'); return undefined; }
    return desktop ? followListening(setHub) : followListeningTogether(setHub);
  }, [demo, desktop]);
  const shown = demo ? 'off' : loudest(hub, ownMic ? 'listening' : waiting ? 'armed' : 'off');
  useEffect(() => { if (desktop) setDesktopListening(shown, lang); }, [shown, desktop, lang]);
  useEffect(() => () => { if (desktop) setDesktopListening('off'); }, [desktop]);
  const open = shown === 'listening' || shown === 'armed';
  useEffect(() => { titleMicrophone(open); return () => titleMicrophone(false); }, [open]);
  return shown;
}
