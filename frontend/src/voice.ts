import { appUrl } from './base-path';
/* HUD v2 · voice loop — browser-side, hands-free conversation.

   The engines (Whisper STT, edge-tts/XTTS) live on the server, but they were built
   for a mic wired to the host. The HUD runs in a browser, so THIS is the missing
   bridge: capture mic audio (getUserMedia + MediaRecorder), VAD-segment one utterance,
   POST it to the local Whisper endpoint (/api/voice/stt), hand the transcript to the
   chat turn, then speak the reply back — server /tts (your cloned voice) with a
   fully-local browser speechSynthesis fallback. Loops until you toggle it off.

   HONESTY: it degrades loudly, never fakes. No mic permission, no local STT installed,
   or an unsupported browser → a clear status/error, not a pretend transcript.

   You can talk over a spoken reply to interrupt it. Nerva's own voice in the microphone does not:
   barge-detector.ts compares what the microphone hears with what plays (H527). The browser's own
   voice cannot be measured, so there you have to speak up. With barge-in off, tap the mic to cut a
   reply short.

   What is said over the reply is recorded from its first words, and stops the answer that is still
   being written too (`onInterrupt`, H611) unless the owner wants only silence. A transcript that is
   what Nerva was just saying is no question.

   A stop phrase that is all somebody says ends the conversation and asks nothing, and short tones say
   when to speak, that it was heard, that Nerva still works and that it is over (H532, voice-controls.ts).

   Covered by jsdom tests with mocked audio and, in a real browser whose microphone
   hears its own playback, by e2e/voice-barge.spec.ts; your own room is yours to try. */
import { useEffect, useRef, useState, useCallback } from 'react';
import { apiGet, getToken } from './api/client';
import { armMic, releaseMic, RENEW_MS } from './mic-lease';
import { listenThroughHub } from './wake-feed';
import { SentenceAggregator, unspokenRemainder } from './sentences';
import { speechText, SpeechStreamFilter } from './speech-text';
import { streamTts } from './api/ttsStream';
import { talkStrings } from './home/talk/strings';
import { micNeedsHttps } from './mic-secure';
import { BargeDetector, STEP_MS } from './barge-detector';
import { isStopPhrase, loadVoiceConfig, SHIPPED, type VoiceConfig } from './voice-controls';
import { VoiceCues, type Cue } from './voice-cues';

// The pause that ends a sentence, how loud speech is and how long it may take: voice-controls.ts.
const CUE_AFTER_MS = 300;    // who says nothing this long is told by a tone to speak; nobody is talked into
const CUE_RINGS_MS = 150;    // the recorder waits for the tone, and this long for the room after it
const THINK_AFTER_MS = 1500; // when Nerva is first heard to be working
const THINK_EVERY_MS = 2500;
const STOPPED = Symbol('a stop phrase');
const TURN_ENDS_MS = 50;     // the page draws the end of an answer before it takes the next question
const HOLD_MAX_MS = 60000;   // hard cap while a talk button is held: the hold, not a pause, ends it
const HOLD_SILENT_RMS = 0.008; // a held recording that never got this loud holds no speech (quiet speech does)
const RECORDER_STOP_MS = 3000; // how long a stopped recorder gets to deliver before we go on without its event
const LEVEL_MS = 20;         // how finely the loudness of a clip is known
const MAYBE_MS = 500;        // a recording begun for a sound that is over again is thrown away after this
const MAYBE_MAX_MS = 2000;   // and it never holds more of Nerva's own voice than this
const OWN_WORDS_MS = 1500;   // how long after a sentence its words may still come back as a transcript
const EAR_TAIL_MS = 600;     // after a sound ends, how long talking still interrupts the reply

/** Whether a transcript is an engine sentinel rather than speech: exactly `[silence]`, or
    `[STT error…]` / `[STT unavailable…]` (the hub's `local_providers.is_stt_sentinel`). Other
    bracketed text — `[laughs] hi`, a command provider's output — is what was said (H613). */
export function isSttSentinel(text: unknown): boolean {
  if (typeof text !== 'string') return false;
  const t = text.trim();
  if (t === '[silence]') return true;
  return t.endsWith(']') && (t.startsWith('[STT error') || t.startsWith('[STT unavailable'));
}

/** Whether *transcript* is Nerva hearing itself: four words or more that stand, in order and nearly
    all of them, in what it was just saying. Fewer can be an answer that takes up its words ("the
    second one"), and those are the person's. */
export function isOwnSpeech(transcript: string, spoken: string[]): boolean {
  const words = (text: string) => text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').match(/[\p{L}\p{N}]+/gu) ?? [];
  const said = words(transcript), own = words(spoken.join(' '));
  if (said.length < 4 || own.length < said.length * 0.8) return false;
  // The longest row of *said* found in order inside a stretch of *own* of about its length.
  const stretch = Math.ceil(said.length * 1.3);
  for (let from = 0; from === 0 || from + said.length * 0.8 <= own.length; from++) {
    const part = own.slice(from, from + stretch);
    let row = new Array(part.length + 1).fill(0);
    for (const word of said) {
      const next = [0];
      for (let i = 1; i <= part.length; i++) next[i] = word === part[i - 1] ? row[i - 1] + 1 : Math.max(row[i], next[i - 1]);
      row = next;
    }
    if (row[part.length] >= Math.ceil(said.length * 0.8)) return true;
  }
  return false;
}

type Recording = { rec: any; chunks: any[]; from: number };
type Playing = { clip: any; levels: number[] | null | undefined };

/** How loud a decoded clip is, one level (root mean square of 40 ms) for every LEVEL_MS. */
export function clipLevels(sound: { length: number; sampleRate: number; getChannelData(channel: number): Float32Array }): number[] {
  const samples = sound.getChannelData(0);
  const hop = Math.max(1, Math.round(sound.sampleRate * LEVEL_MS / 1000));
  const levels: number[] = [];
  for (let from = 0; from < samples.length; from += hop) {
    let sum = 0;
    const to = Math.min(samples.length, from + 2 * hop);
    for (let i = from; i < to; i++) sum += samples[i] * samples[i];
    levels.push(Math.sqrt(sum / (to - from)));
  }
  return levels;
}

/** Match one of the owner's wake words, as a word of its own, in what the browser heard, and extract any trailing
    command spoken in the same breath (H5.16, H533). */
export function matchWakePhrase(transcript: unknown, words: readonly string[] = ['jarvis', 'nerva']): { triggered: boolean; remainder: string } {
  const wanted = words.map((word) => word.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).filter(Boolean);
  if (typeof transcript !== 'string' || !wanted.length) return { triggered: false, remainder: '' };
  const m = transcript.trim().match(new RegExp(`(?<![\\p{L}\\p{N}])(?:hey\\s+|ok\\s+|salut\\s+)?(?:${wanted.join('|')})(?![\\p{L}\\p{N}])[\\s,.:;!?-]*(.*)$`, 'iu'));
  if (!m) return { triggered: false, remainder: '' };
  return { triggered: true, remainder: (m[1] || '').trim() };
}

function getSpeechRecognitionCtor(): (new () => any) | null {
  if (typeof window === 'undefined') return null;
  const w = window as any;
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

function browserSpeak(text, lang, cancelled) {
  return new Promise((resolve) => {
    try {
      if (typeof window === 'undefined' || !('speechSynthesis' in window)) return resolve(null);
      if (cancelled && cancelled()) return resolve(null);
      const u = new SpeechSynthesisUtterance(text);
      u.lang = lang === 'ro' ? 'ro-RO' : 'en-US';
      u.onend = () => resolve(null);
      u.onerror = () => resolve(null);
      window.speechSynthesis.speak(u);
    } catch { resolve(null); }
  });
}

export function useVoice({ lang = 'ro', mode = 'hands-free', ttsSource = 'server', micMuted = false, barge = false, wakeWord = false, wakeBy = 'browser', cues, onTurn, onInterrupt, onStop }: { lang?: string; mode?: string; ttsSource?: string; micMuted?: boolean; barge?: boolean; wakeWord?: boolean; wakeBy?: 'hub' | 'browser'; cues?: boolean; onTurn?: (...args: any[]) => any; onInterrupt?: () => void; onStop?: () => void } = {}) {
  const supported = typeof navigator !== 'undefined'
    && !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)
    && typeof window !== 'undefined' && 'MediaRecorder' in window;
  const wakeSupported = Boolean(getSpeechRecognitionCtor());

  const [caps, setCaps] = useState(null);
  const [status, setStatus] = useState('off');  // off | idle | listening | transcribing | speaking | interrupted | error
  const [error, setError] = useState(null);
  const [transcript, setTranscript] = useState('');
  const [level, setLevel] = useState(0);
  const [active, setActive] = useState(false);
  const [bargeInterrupted, setBargeInterrupted] = useState(false);
  const [standby, setStandby] = useState(false);   // the browser listens for the wake word
  const [micLive, setMicLive] = useState(false);   // the microphone itself is open (the loop can outlive it)
  const [busy, setBusyState] = useState(false);    // a recording is on its way to an answer
  const [sounding, setSounding] = useState(false); // a clip or the browser voice plays now; false in the silence between two sentences
  const [reading, setReading] = useState(false);   // a reply is being read out: from its first sound to its end or cut, silences included
  // H247: who holds the microphone when the hub refused this tab (a take-over is offered).
  const [micHolder, setMicHolder] = useState<string | null>(null);
  const renewRef = useRef<any>(null);
  const leasedRef = useRef(false);
  // The lease is the tab's, not one start's: whether the hub has given it to this tab since it was last
  // handed back, and how many starts still wait for the hub or for the permission prompt.
  const armedRef = useRef(false);
  const startsRef = useRef(0);

  const streamRef = useRef(null);
  const acRef = useRef(null);
  const anRef = useRef(null);
  const recRef = useRef(null);
  const audioRef = useRef(null);
  const activeRef = useRef(false);
  // The VAD level meter's interval. Held in a ref because clearing it used to depend
  // on the recorder firing `onstop` — so a recorder that errors, or one that never
  // fires the event, left a 60 ms timer calling setLevel() on an unmounted component
  // forever. Cleanup must not need a browser event to arrive.
  const levelIvRef = useRef(null);
  const cancelSpeakRef = useRef(null);
  const endSoundRef = useRef<null | (() => void)>(null);   // ends the wait for the sound that plays now
  // What plays now, for the ear: its loudness over time, null when nobody can say (the browser's own
  // voice, a clip that does not decode), undefined while that is being worked out.
  const playsRef = useRef<null | Playing>(null);
  const onInterruptRef = useRef(onInterrupt); onInterruptRef.current = onInterrupt;   // somebody talks over the reply
  const onStopRef = useRef(onStop); onStopRef.current = onStop;   // a stop phrase, while an answer is still being written
  const configRef = useRef<VoiceConfig>(SHIPPED);
  const [config, setConfig] = useState<VoiceConfig>(SHIPPED);
  const [ended, setEnded] = useState(false);               // a stop phrase ended the last conversation
  const [finished, setFinished] = useState(0);             // how many conversations came to their end by themselves
  const cuesRef = useRef(cues); cuesRef.current = cues;     // this browser's own choice; undefined: the owner's setting
  const tonesRef = useRef<VoiceCues | null>(null);
  const thinkRef = useRef<any>(null);
  const ringsRef = useRef(0);                              // until when a tone may still be in the microphone
  const tellRef = useRef(false);                           // the next recording may begin with the tone that says "speak"
  const leaveTurnRef = useRef<null | (() => void)>(null);  // stops waiting for the answer that is still being written
  const overRef = useRef<Recording | null>(null);          // what is, or may be, somebody talking over the reply
  const spokenRef = useRef<Array<{ words: string; until: number }>>([]);   // what Nerva said last; until = 0: it says it now
  const [heardItself, setHeardItself] = useState(false);   // the last thing heard was Nerva's own words
  const [waiting, setWaiting] = useState(false);           // your next question waits for the end of the last answer
  const earRef = useRef(new BargeDetector());              // what it learned of this room stays from reply to reply
  // The last reply's own figures, for the voice settings: null until there is one.
  const [measured, setMeasured] = useState<null | { firstSoundMs: number | null; echo: number | null; delayMs: number | null }>(null);
  const wordsAtRef = useRef(0);                            // when the first words of the reply arrived; 0 once it sounds
  const onTurnRef = useRef(onTurn);
  onTurnRef.current = onTurn;
  const langRef = useRef(lang);
  langRef.current = lang;
  const modeRef = useRef(mode); modeRef.current = mode;             // 'hands-free' | 'ptt'
  const ttsRef = useRef(ttsSource); ttsRef.current = ttsSource;     // 'server' | 'browser' | 'off'
  const micMutedRef = useRef(micMuted); micMutedRef.current = micMuted;
  const bargeRef = useRef(barge); bargeRef.current = barge;          // talking over a reply interrupts it
  // Monotonic start generation. `getUserMedia()` can sit on a permission prompt for
  // seconds; a stop(), a lost permission or an unmount in that window must WIN. Every
  // start takes a generation, and anything that cancels bumps it — so a late-resolving
  // permission finds itself stale, kills the tracks it was handed, and publishes nothing.
  // Without this, releasing push-to-talk while the prompt is up still opens the mic.
  const startGenRef = useRef(0);
  const statusRef = useRef('off');
  const busyRef = useRef(false);
  const setBusy = (on) => { busyRef.current = on; setBusyState(on); };
  // Hold to talk: `holdRef` = this activation records until finish(); `endingRef` = its recording
  // is over, so the loop ends after this turn; `handedRef` = its words were given to onTurn.
  const holdRef = useRef(false);
  const endingRef = useRef(false);
  const handedRef = useRef(false);
  const refusedRef = useRef('');   // why the app did not take the words of this turn
  const endRecRef = useRef<null | (() => void)>(null);
  const setStat = (s) => { statusRef.current = s; setStatus(s); };  // status + ref (avoids stale-closure reads)

  // capabilities — honest "what can this host actually do"
  useEffect(() => {
    let alive = true;
    fetch(appUrl('/api/voice/capabilities')).then((r) => (r.ok ? r.json() : null)).then((c) => { if (alive && c) setCaps(c); }).catch(() => {});
    return () => { alive = false; };
  }, []);

  const mountedRef = useRef(true);
  const refreshConfig = () => { void loadVoiceConfig().then((read) => { if (read && mountedRef.current) { configRef.current = read; setConfig(read); } }); };
  useEffect(() => { mountedRef.current = true; refreshConfig(); return () => { mountedRef.current = false; }; }, []);

  /** Play a tone, unless they are off. How long it is heard, in milliseconds. */
  function cue(name: Cue): Promise<number> {
    if (!(cuesRef.current ?? configRef.current.cues)) return Promise.resolve(0);
    tonesRef.current ??= new VoiceCues();
    return tonesRef.current.play(name).then((lasts) => {
      if (lasts) ringsRef.current = Date.now() + lasts + CUE_RINGS_MS;
      return lasts;
    });
  }
  function endThinking() { if (thinkRef.current) { clearTimeout(thinkRef.current); thinkRef.current = null; } }
  function startThinking() {
    endThinking();
    const again = () => { void cue('thinking'); thinkRef.current = setTimeout(again, THINK_EVERY_MS); };
    thinkRef.current = setTimeout(again, THINK_AFTER_MS);
  }

  const tok = (extra?: any) => { const h = extra || {}; const t = getToken(); if (t) h['X-User-Token'] = t; return h; };

  async function ensureStream(gen) {
    if (streamRef.current) return streamRef.current;
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    if (gen !== startGenRef.current) {
      // superseded while the prompt was open — hang up on the mic and publish nothing
      try { stream.getTracks().forEach((t) => t.stop()); } catch { /* ignore */ }
      return null;
    }
    streamRef.current = stream;
    try {
      const AC = window.AudioContext || (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      const ac = new AC();
      try { ac.resume && ac.resume(); } catch { /* ignore */ }
      const src = ac.createMediaStreamSource(stream);
      // about 40 ms of sound, so the ear misses nothing between two looks
      const an = ac.createAnalyser(); an.fftSize = 2 ** Math.ceil(Math.log2((ac.sampleRate || 48000) * STEP_MS / 1000));
      src.connect(an);
      acRef.current = ac; anRef.current = an;
    } catch { /* analyser optional — VAD just won't fire, manual stop still works */ }
    return stream;
  }

  function releaseStream() {
    // First, and unconditionally: the meter stops here, not on an event we hope for.
    if (levelIvRef.current) { clearInterval(levelIvRef.current); levelIvRef.current = null; }
    dropLease();                         // H247: every end of the loop gives the microphone back
    dropOver();
    try { if (recRef.current && recRef.current.state !== 'inactive') recRef.current.stop(); } catch { /* */ }
    try { if (streamRef.current) streamRef.current.getTracks().forEach((t) => t.stop()); } catch { /* */ }
    try { if (acRef.current) acRef.current.close(); } catch { /* */ }
    streamRef.current = null; acRef.current = null; anRef.current = null;
    setMicLive(false);
  }

  function rms() {
    const an = anRef.current; if (!an) return 0;
    const buf = new Uint8Array(an.fftSize); an.getByteTimeDomainData(buf);
    let s = 0; for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; s += v * v; }
    return Math.sqrt(s / buf.length);
  }

  function pickMime() {
    const opts = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4'];
    for (const m of opts) { try { if (window.MediaRecorder && MediaRecorder.isTypeSupported(m)) return m; } catch { /* */ } }
    return '';
  }

  function soundStarts() {
    endThinking();
    setSounding(true); setReading(true);
    if (!wordsAtRef.current) return;
    const firstSoundMs = Date.now() - wordsAtRef.current;
    wordsAtRef.current = 0;
    setMeasured((m) => ({ echo: m?.echo ?? null, delayMs: m?.delayMs ?? null, firstSoundMs }));
  }
  // Only the sound that plays now may end it: a cut clip can report its end while the next one plays.
  function soundEnds(done) {
    if (endSoundRef.current !== done) return;
    endSoundRef.current = null; playsRef.current = null; setSounding(false);
    for (const said of spokenRef.current) said.until ||= Date.now();
  }

  function nowSays(words: string) { spokenRef.current = [...spokenRef.current.slice(-9), { words, until: 0 }]; }

  // Play one audio buffer to completion (or until cancelled). Sets audioRef so the
  // barge-in / cancelSpeak path can pause it. Resolves on end/error/cancel — never rejects.
  function playAudioBlob(blob, isCancelled, words = '') {
    return new Promise((resolve) => {
      if (isCancelled && isCancelled()) return resolve(null);
      let url;
      try { url = URL.createObjectURL(blob); } catch { return resolve(null); }
      const a = new Audio(url);
      audioRef.current = a;
      const done = () => { try { URL.revokeObjectURL(url); } catch { /* */ } soundEnds(done); resolve(null); };
      a.onended = done; a.onerror = done;
      nowSays(words);
      endSoundRef.current = done;
      const plays: Playing = playsRef.current = { clip: a, levels: undefined };
      if (bargeRef.current && acRef.current) {
        Promise.resolve().then(() => blob.arrayBuffer()).then((bytes) => acRef.current.decodeAudioData(bytes))
          .then((sound) => { plays.levels = clipLevels(sound); }).catch(() => { plays.levels = null; });
      }
      a.play().then(() => { if (endSoundRef.current === done) soundStarts(); }, done);
    });
  }

  // The browser's own voice, under the same rules as playAudioBlob.
  function playBrowserVoice(text, isCancelled) {
    return new Promise((resolve) => {
      const done = () => { soundEnds(done); resolve(null); };
      endSoundRef.current = done;
      playsRef.current = { clip: null, levels: null };
      nowSays(text);
      if (!isCancelled() && typeof window !== 'undefined' && 'speechSynthesis' in window) soundStarts();
      browserSpeak(text, langRef.current, isCancelled).then(done);
    });
  }

  // Silence what plays now. A paused clip never fires `ended`, so its wait is ended here:
  // otherwise the turn would hang on a sound nobody hears.
  function cutSound() {
    try { if (audioRef.current) audioRef.current.pause(); } catch { /* */ }
    try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch { /* */ }
    if (endSoundRef.current) endSoundRef.current();
    setReading(false);
  }

  /** How loud Nerva is now: 0 for silence, null when nobody can say, undefined when not known yet. */
  function ownLevel(): number | null | undefined {
    const plays = playsRef.current;
    if (!plays) return 0;
    if (plays.levels === undefined) return undefined;
    if (plays.levels === null) return null;
    return plays.levels[Math.floor(plays.clip.currentTime * 1000 / LEVEL_MS)] ?? 0;
  }

  /** Listen for somebody who talks over the reply, from now until the returned function is called.
      Only while it sounds: talk in the room while Nerva works, or looks something up between two
      sentences, stops nothing. */
  function openEar(): () => void {
    if (!bargeRef.current || !anRef.current) return () => {};
    const ear = earRef.current;
    ear.rest();
    let soundedAt = 0; let maybeAt = 0;
    const iv = setInterval(() => {
      const now = Date.now();
      if (playsRef.current) soundedAt = now;
      if (now - soundedAt > EAR_TAIL_MS) { ear.rest(); dropOver(); return; }
      const own = ownLevel();
      if (own === undefined) return;
      const heard = ear.hear(now, rms(), own);
      if (heard) maybeAt = now;
      // The recorder starts at the first sound that may be somebody, so that their first words are in it.
      if (heard && !overRef.current && modeRef.current !== 'ptt') overRef.current = openRecorder();
      else if (!heard && overRef.current && (now - maybeAt > MAYBE_MS || now - overRef.current.from > MAYBE_MAX_MS)) dropOver();
      if (heard !== 'barge') return;
      setBargeInterrupted(true);
      setStat('interrupted');
      const over = overRef.current; overRef.current = null;
      if (cancelSpeakRef.current) cancelSpeakRef.current();
      overRef.current = over;
      if (onInterruptRef.current) onInterruptRef.current();
      if (leaveTurnRef.current) leaveTurnRef.current();
    }, STEP_MS);
    let open = true;
    return () => {
      if (!open) return;         // what somebody says over the reply outlives it
      open = false;
      clearInterval(iv);
      dropOver();
      if (ear.echo !== null) setMeasured((m) => ({ firstSoundMs: m?.firstSoundMs ?? null, echo: ear.echo, delayMs: ear.delayMs }));
    };
  }

  /** A recorder that has started, or null when this browser gives none. */
  function openRecorder(): Recording | null {
    const stream = streamRef.current; if (!stream) return null;
    const chunks = [];
    try {
      const m = pickMime(); const rec = m ? new MediaRecorder(stream, { mimeType: m }) : new MediaRecorder(stream);
      rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
      rec.start();
      return { rec, chunks, from: Date.now() };
    } catch { return null; }
  }

  function dropOver() {
    const over = overRef.current; overRef.current = null;
    if (!over) return;
    try { over.rec.ondataavailable = null; if (over.rec.state !== 'inactive') over.rec.stop(); } catch { /* */ }
  }

  // record ONE utterance → { blob: Blob | null, spoke: whether somebody was heard }. Its end is a pause (VAD), or finish() for a held button;
  // a recording ended by hand in which the meter never heard speech is dropped.
  // *over*: what somebody began to say over the reply, with the recorder that already has it.
  function recordUtterance(live, over: Recording | null = null) {
    return new Promise((resolve) => {
      const opened = over ?? openRecorder(); if (!opened) return resolve({ blob: null, spoke: false });
      const { rec, chunks } = opened;
      recRef.current = rec;
      const hold = holdRef.current;
      let byHand = hold; let metered = false; let peak = 0;
      // The tone that says "speak now" is not recorded and not taken for somebody.
      let tell = !over && tellRef.current && typeof rec.pause === 'function' && typeof rec.resume === 'function';
      let deafUntil = over ? 0 : ringsRef.current;
      tellRef.current = false;
      const deaf = () => Date.now() < deafUntil;
      if (deaf() && typeof rec.pause === 'function') { try { rec.pause(); } catch { /* it is in the recording then */ } }
      const sample = () => {
        const lv = rms();
        // A suspended audio context reads as silence: then only the hub can tell.
        if (anRef.current && (!acRef.current || (acRef.current.state || 'running') === 'running')) { metered = true; peak = Math.max(peak, lv); }
        return lv;
      };
      const settle = () => {
        clearInterval(iv);
        if (levelIvRef.current === iv) levelIvRef.current = null;
        if (endRecRef.current === end) endRecRef.current = null;
        const silent = byHand && metered && peak < HOLD_SILENT_RMS;
        const blob = chunks.length && !silent ? new Blob(chunks, { type: chunks[0].type || 'audio/webm' }) : null;
        resolve({ blob, spoke: !!blob && (hold || !metered || !!speechAt) });
      };
      const end = () => {
        byHand = true; if (!deaf()) sample();
        try { if (rec.state !== 'inactive') rec.stop(); } catch { /* */ }
        setTimeout(settle, RECORDER_STOP_MS);    // a recorder that never fires `stop` still sends
      };
      endRecRef.current = end;
      rec.onstop = settle;
      const t0 = opened.from; let speechAt = over ? t0 : 0; let lastVoice = over ? Date.now() : 0;
      const iv = setInterval(() => {
        if (deaf() && live()) return;
        if (rec.state === 'paused') { try { rec.resume(); } catch { /* it ends below */ } }
        const lv = sample(); setLevel(lv);
        const now = Date.now();
        if (tell && metered && !speechAt && lv < configRef.current.speech_level && now - t0 >= CUE_AFTER_MS) {
          tell = false; deafUntil = Infinity;
          try { rec.pause(); } catch { deafUntil = 0; return; }
          void cue('start').then((lasts) => { deafUntil = lasts ? ringsRef.current : 0; });
          return;
        }
        if (lv >= configRef.current.speech_level) { if (!speechAt) speechAt = now; lastVoice = now; }
        const dur = now - t0;
        const ended = hold ? dur > HOLD_MAX_MS : (speechAt && now - lastVoice > configRef.current.silence_ms)
          || dur > configRef.current.max_utterance_ms || (!speechAt && dur > configRef.current.wait_speech_ms);
        if (ended || !live()) { try { if (rec.state !== 'inactive') rec.stop(); } catch { /* */ } }
      }, 60);
      levelIvRef.current = iv;
    });
  }

  async function transcribe(blob) {
    if (!blob || blob.size < 1400) return { text: '', stop: false };   // too short to be real speech
    const res = await fetch(appUrl(`/api/voice/stt?lang=${encodeURIComponent(langRef.current)}`), { method: 'POST', headers: tok({ 'Content-Type': blob.type || 'audio/webm' }), body: blob });
    if (res.status === 503) {
      const why = await res.json().then((b) => b && b.stt_error, () => null);     // installed, and its model did not load
      setCaps((c) => ({ ...(c || {}), stt: false, stt_error: why || null }));
      throw new Error(why || 'local STT not installed (pip install faster-whisper)');
    }
    if (!res.ok) throw new Error(await res.json().then((b) => b && b.error, () => null) || 'stt ' + res.status);   // 502: your transcription server
    const d = await res.json();
    const t = (d && d.text || '').trim();
    if (!t || isSttSentinel(t)) return { text: '', stop: !!(d && d.stop === true) };    // [silence] / [STT unavailable] / [STT error…] → nothing said
    return { text: t, stop: d.stop === true };
  }

  async function listenOnce(live) {
    const over = overRef.current; overRef.current = null;
    const from = over ? over.from : Date.now();
    setError(null); setStat('listening'); setTranscript('');
    let blob = null, spoke = false;
    try { ({ blob, spoke } = await recordUtterance(live, over) as any); } catch { /* */ }
    if (!live()) return '';
    setLevel(0);
    // A held recording is over (let go, or the cap): the microphone has no more to hear.
    if (holdRef.current || endingRef.current) { endingRef.current = true; releaseStream(); }
    setStat('transcribing'); setBusy(true);
    if (spoke) { void cue('stop'); startThinking(); }
    try {
      const { text, stop: stopped } = await transcribe(blob);
      const lately = spokenRef.current.filter((said) => !said.until || said.until > from - OWN_WORDS_MS).map((said) => said.words);
      const own = isOwnSpeech(text, lately);
      setHeardItself(own);
      if (own || stopped || !text) endThinking();
      if (own) tellRef.current = true;
      return own ? '' : stopped ? STOPPED : text;
    }
    catch (e) { if (!live()) return ''; endThinking(); void cue('end'); setBusy(false); setError(String((e && e.message) || e)); setStat('error'); activeRef.current = false; setActive(false); releaseStream(); return ''; }
  }

  const speak = useCallback(async (reply) => {
    // H526: the reply as it should be heard — no code, reasoning, markup, emoji or
    // unread symbols — for the browser voice and the hub alike. Nothing left: silence.
    const text = speechText(reply, langRef.current);
    if (!text || ttsRef.current === 'off') return;
    if (cancelSpeakRef.current) cancelSpeakRef.current();
    setBargeInterrupted(false);
    let cancelled = false;
    const closeEar = openEar();
    cancelSpeakRef.current = () => {
      cancelled = true;
      closeEar();
      cutSound();
    };
    try {
      // 'browser' → fully-local speechSynthesis; 'server' → cloned voice via /tts, fall back to local
      if (ttsRef.current === 'browser') {
        await playBrowserVoice(text, () => cancelled);
      } else {
        // H5.16: try sentence-level streaming first — each sentence plays as soon as it's
        // synthesized, so audio starts after sentence #1 instead of the whole reply. The
        // endpoint is opt-in server-side (default off → 409), so this falls back cleanly to
        // the whole-reply /tts path below. 'streamed' means we already played the audio.
        const streamed = await streamTts(
          text, langRef.current,
          (frame) => playAudioBlob(new Blob([frame.audio as BlobPart], { type: 'audio/mpeg' }), () => cancelled, frame.text) as Promise<void>,
          { headers: tok(), cancelled: () => cancelled },
        );
        if (!cancelled && streamed !== 'streamed' && streamed !== 'cancelled') {
          // Whole-reply fallback (unchanged behavior): synthesize the full reply, then play.
          const res = await fetch(appUrl('/tts'), { method: 'POST', headers: tok({ 'Content-Type': 'application/json' }), body: JSON.stringify({ text, lang: langRef.current }) });
          if (!cancelled) {
            if (res.status === 204) {
              // the hub found nothing to say (H526): silence, not a fallback voice
            } else if (res.ok) {
              const blob = await res.blob();
              if (!cancelled) await playAudioBlob(blob, () => cancelled, text);
            } else {
              await playBrowserVoice(text, () => cancelled);  // local fallback, no network
            }
          }
        }
      }
    } catch { if (!cancelled) await playBrowserVoice(text, () => cancelled); }
    finally {
      closeEar();
      if (!cancelled) { audioRef.current = null; setReading(false); }   // once cut, what plays now is another reply's
    }
  }, []);

  const cancelSpeak = useCallback(() => { if (cancelSpeakRef.current) cancelSpeakRef.current(); }, []);

  /* H5.16 — speak WHILE the reply streams.
   *
   * `speak()` above (and the /tts/stream chunking behind it) only starts once the
   * whole turn has resolved: sentence #1 waits for the last token of the last
   * sentence. This session feeds live token deltas through the browser-side
   * SentenceAggregator and synthesizes each sentence the moment it closes, so
   * audio begins while the model is still generating.
   *
   * Bounded and fail-safe: playback is strictly sequential (a chained promise, so
   * sentences can never overlap or reorder), barge-in/cancel tears the whole
   * session down, and if ANY sentence fails to synthesize the session marks
   * itself not-spoken so `loop()` falls back to the existing whole-reply path
   * rather than dropping part of the answer silently.
   */
  const speakStreamRef = useRef(null);

  const beginSpeakStream = useCallback(() => {
    if (ttsRef.current === 'off') { speakStreamRef.current = null; return; }
    if (cancelSpeakRef.current) cancelSpeakRef.current();
    setBargeInterrupted(false);
    wordsAtRef.current = 0;
    const session = {
      filter: new SpeechStreamFilter(),   // H526: code/reasoning split across deltas never spoken
      agg: new SentenceAggregator(),
      chain: Promise.resolve(),
      spoke: false,
      failed: false,
      words: false,
      cancelled: false,
      spokenSentences: [],   // sentences that PLAYED, so a fallback can skip them
      cut: null,
      closeEar: openEar(),
    };
    speakStreamRef.current = session;
    cancelSpeakRef.current = session.cut = () => {
      session.cancelled = true;
      session.closeEar();
      cutSound();
    };
  }, []);

  const enqueueSentence = (session, sentence) => {
    session.chain = session.chain.then(async () => {
      if (session.cancelled || session.failed || !sentence.trim()) return;
      // H526: the sentence as it should be heard; one with nothing to say (an emoji, a
      // stray marker) is skipped — any fallback re-normalises it away too.
      const spoken = speechText(sentence, langRef.current);
      if (!spoken) return;
      try {
        if (ttsRef.current === 'browser') {
          await playBrowserVoice(spoken, () => session.cancelled);
        } else {
          const res = await fetch(appUrl('/tts'), {
            method: 'POST',
            headers: tok({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ text: spoken, lang: langRef.current }),
          });
          if (session.cancelled) return;
          if (res.status === 204) return;   // the hub found nothing to say: no empty clip
          if (!res.ok) { session.failed = true; return; }
          const blob = await res.blob();
          if (session.cancelled) return;
          await playAudioBlob(blob, () => session.cancelled, spoken);
        }
        if (!session.cancelled) {
          session.spoke = true;
          session.spokenSentences.push(sentence);
        }
      } catch { session.failed = true; }
    });
  };

  /** Feed one streamed token delta; speaks any sentence that just closed. */
  const pushSpeakDelta = useCallback((delta) => {
    const session = speakStreamRef.current;
    if (!session || session.cancelled || session.failed) return;
    if (!session.words && delta) { session.words = true; wordsAtRef.current = Date.now(); }
    for (const sentence of session.agg.push(session.filter.push(String(delta || '')))) {
      enqueueSentence(session, sentence);
    }
  }, []);

  /** Close the session; report how much of the reply actually played. */
  const endSpeakStream = useCallback(async () => {
    const session = speakStreamRef.current;
    speakStreamRef.current = null;
    if (!session) return { complete: false, cancelled: false, spokenSentences: [] };
    if (!session.cancelled && !session.failed) {
      const tail = [...session.agg.push(session.filter.flush()), ...session.agg.flush()];
      for (const sentence of tail) enqueueSentence(session, sentence);
    }
    await session.chain;
    session.closeEar();
    if (cancelSpeakRef.current === session.cut) cancelSpeakRef.current = null;   // nothing left to cut
    return {
      complete: session.spoke && !session.failed && !session.cancelled,
      cancelled: session.cancelled,
      spokenSentences: session.spokenSentences,
    };
  }, []);

  // `gen` is the start this loop belongs to. After a stop() a newer start may already be running:
  // the old loop then ends without handing over its words or touching the new one's microphone.
  async function loop(gen: number, initialTranscript?: string) {
    const live = () => activeRef.current && gen === startGenRef.current;
    let seeded = typeof initialTranscript === 'string' ? initialTranscript.trim() : '';
    let earlier: Promise<unknown> | null = null;   // an answer that was talked over and has not ended yet
    tellRef.current = true;
    while (live()) {
      handedRef.current = false;
      // "Hey Nerva, stop" is a stop phrase too: what was said after the wake word is not asked.
      const text = !seeded ? await listenOnce(live) : isStopPhrase(seeded, configRef.current.stop_phrases) ? STOPPED : seeded;
      seeded = '';
      if (!live()) break;
      if (text === STOPPED) {      // it ends, with the answer that is still being written; nothing is asked
        setBusy(false); setEnded(true); void cue('end');
        if (earlier && onStopRef.current) onStopRef.current();
        break;
      }
      if (!text) {
        setBusy(false);
        if (modeRef.current === 'ptt' || endingRef.current) void cue('end');    // nothing was heard, and nobody listens any more
      }
      else {
        setTranscript(text);
        if (earlier) {      // it is being stopped, or written to its end; one conversation takes one question at a time
          setWaiting(true);
          await earlier; earlier = null;
          setWaiting(false);
          await new Promise((next) => setTimeout(next, TURN_ENDS_MS));
          if (!live()) break;
        }
        let reply = '';
        // H5.16: open a streaming-speak session BEFORE the turn so token deltas
        // can be spoken as they arrive (app.tsx forwards them via pushSpeakDelta).
        beginSpeakStream();
        if (ttsRef.current !== 'off') setStat('speaking');
        handedRef.current = true; setBusy(true); refusedRef.current = '';
        const turn = (async () => { try { return (onTurnRef.current && (await onTurnRef.current(text))) || ''; } catch { return ''; } })();
        let leaveNow = () => {};
        const left = new Promise<null>((leave) => { leaveNow = () => leave(null); });
        leaveTurnRef.current = leaveNow;
        const answer = await Promise.race([turn, left]);
        if (leaveTurnRef.current === leaveNow) leaveTurnRef.current = null;
        if (ttsRef.current === 'off' || answer === null || !answer) endThinking();   // otherwise its first sound does
        if (!live()) break;
        setBusy(false);
        if (answer === null) {      // talked over while it was being written: hear them now, it ends by itself
          speakStreamRef.current = null; earlier = turn;
          if (modeRef.current === 'ptt') break;
          continue;
        }
        reply = answer;
        const streamed = await endSpeakStream();
        if (!live()) break;
        // Hands-free just listens again; a sentence said on purpose must not vanish without a word.
        if (refusedRef.current && (endingRef.current || modeRef.current === 'ptt')) { setReading(false); setError(refusedRef.current); setStat('error'); break; }
        // Fall back only for the part that never played: replaying the whole
        // reply after sentence #1 already streamed would read the opening
        // twice, and a barge-in (cancelled) asked for silence, not a restart.
        if (reply && ttsRef.current !== 'off' && !streamed.complete && !streamed.cancelled) {
          const remainder = unspokenRemainder(reply, streamed.spokenSentences);
          if (remainder) { setStat('speaking'); await speak(remainder); }
        }
        endThinking();
        if (live()) setReading(false);
        tellRef.current = true;                  // your turn again
      }                                          // (silence → just listen again in hands-free)
      if (modeRef.current === 'ptt' || endingRef.current) break;   // push-to-talk, a held button: one turn per activation
    }
    if (gen !== startGenRef.current) return;     // stop() already cleaned up, and a newer start may own the mic
    // natural loop exit (PTT one-shot, a finished hold, an error) → free the mic and go idle
    setBusy(false);
    activeRef.current = false; setActive(false); setFinished((n) => n + 1); releaseStream();
    if (statusRef.current !== 'error') setStat('off');
    setLevel(0);
  }

  // H247: the lease is released with the loop, whatever ends it.
  function dropLease() {
    if (renewRef.current) { clearInterval(renewRef.current); renewRef.current = null; }
    if (leasedRef.current || armedRef.current) { leasedRef.current = false; armedRef.current = false; releaseMic(); }
  }

  /** An overtaken or refused start hands the lease back, unless a newer start or a running loop needs it. */
  function giveBack() {
    if (startsRef.current > 1 || activeRef.current || !armedRef.current) return;   // the caller still counts as one
    dropLease();
  }

  const start = useCallback(async (opts?: any) => {
    if (!supported) {
      setError(micNeedsHttps() ? talkStrings('en').voiceNeedsHttpsFull : 'Voice not supported in this browser');
      setStat('error'); return;
    }
    // A held button starts afresh over hands-free listening or a playing reply, but never over a
    // sentence that is still waiting for its answer.
    const hold = !!(opts && opts.hold === true);
    const restart = activeRef.current && hold && !busyRef.current;
    if (activeRef.current && !restart) return;
    if (micMutedRef.current) { setError('Mic is muted — unmute Nerva to use voice'); setStat('error'); return; }
    if (caps && caps.stt === false) { setError(caps.stt_error || 'Local speech-to-text not installed on the server (pip install faster-whisper)'); setStat('error'); return; }
    if (restart) stopRef.current(true);
    setError(null); setMicHolder(null); setEnded(false);
    refreshConfig();
    const gen = ++startGenRef.current;
    holdRef.current = hold; endingRef.current = false; handedRef.current = false;
    startsRef.current++;
    try {
      // H247: ask the hub for this device's microphone before opening it.
      const lease = await armMic(!!(opts && opts.takeOver === true));
      if (lease.ok) armedRef.current = true;
      if (gen !== startGenRef.current) { giveBack(); return; }
      if (lease.ok === false) {
        giveBack();
        setError(lease.message); setMicHolder(lease.code === 'mic_busy' ? (lease.holder || null) : null); setStat('error');
        return;
      }
      leasedRef.current = true;
      let stream = null;
      try { stream = await ensureStream(gen); } catch {
        // A rejection from a SUPERSEDED start must stay silent: it would otherwise overwrite
        // the OFF state a stop() just set, or report an error over a newer capture that is
        // already running. Only the current generation may publish permission-denied.
        if (gen !== startGenRef.current) { giveBack(); return; }
        dropLease();
        setError('Microphone permission denied'); setStat('error'); return;
      }
      // cancelled while the permission prompt was up: never go active, never enter the loop
      if (!stream || gen !== startGenRef.current) { giveBack(); return; }
      activeRef.current = true; setActive(true); setMicLive(true); setStat('idle');
    } finally { startsRef.current--; }
    // Renew the lease while the loop runs; a refusal (taken over, consent withdrawn) ends it.
    renewRef.current = setInterval(async () => {
      const again = await armMic(false, true);
      if (again.ok === false && leasedRef.current && activeRef.current && gen === startGenRef.current) {
        stopRef.current();
        setError(again.code === 'mic_busy' ? `The microphone was taken by ${again.holder}.` : again.message);
        setMicHolder(again.code === 'mic_busy' ? (again.holder || null) : null); setStat('error');
      }
    }, RENEW_MS);
    const initialTranscript = opts && typeof opts.initialTranscript === 'string' ? opts.initialTranscript : '';
    loop(gen, initialTranscript);
  }, [supported, caps]);

  const stop = useCallback((again?: unknown) => {
    endThinking();
    if ((activeRef.current || startsRef.current) && again !== true) void cue('end');    // `again`: a held button goes on from here
    startGenRef.current++;               // invalidate any start still awaiting permission
    activeRef.current = false; setActive(false); setBargeInterrupted(false); setBusy(false); setWaiting(false);
    if (cancelSpeakRef.current) cancelSpeakRef.current();
    releaseStream(); setStat('off'); setLevel(0);
  }, []);
  const stopRef = useRef(stop); stopRef.current = stop;
  const startRef = useRef(start); startRef.current = start;

  /** Let go of the talk button: close the microphone now, send what was said, and end after its
      answer. Before the microphone has opened there is nothing to send, so the start is cancelled. */
  const finish = useCallback(() => {
    if (!activeRef.current) { stopRef.current(); return; }
    endingRef.current = true;
    // Busy from here on: until the recorder has reported its end, a second press would throw the sentence away.
    if (endRecRef.current) { setBusy(true); endRecRef.current(); }   // before the tracks go, so the recorder keeps its audio
    releaseStream(); setLevel(0);
  }, []);

  // Muting closes the microphone at once, whatever opened it. A recording that is not a question yet is thrown away, a
  // start that still waits never opens it, an asked question keeps its answer, and hands-free does not listen again.
  useEffect(() => {
    if (!micMuted || (!activeRef.current && !startsRef.current)) return;
    if (!handedRef.current) { stopRef.current(); return; }
    endingRef.current = true; releaseStream(); setLevel(0);
  }, [micMuted]);

  /** Throw away a finished recording whose words are not a question yet; an asked one keeps its reply. */
  const discard = useCallback(() => {
    if (activeRef.current && endingRef.current && !handedRef.current) stopRef.current();
  }, []);

  /** onTurn's way to say that it did not take the words, and why. */
  const refuse = useCallback((why: string) => { refusedRef.current = why; }, []);

  /** Take the microphone from the surface that holds it on this device (H247). */
  const takeOver = useCallback(() => start({ takeOver: true }), [start]);

  const toggle = useCallback(() => { if (activeRef.current) stop(); else start(); }, [start, stop]);

  // H5.16: opt-in browser wake-word standby ("hey jarvis" / "hey nerva"). Default off;
  // runs only while the main voice loop is idle and unmuted, acquiring and renewing the
  // H247 hub microphone lease before opening the microphone. With `wakeBy: 'hub'` the page's own hub
  // listens (wake-feed.ts, H533); `browser` is the browser's SpeechRecognition, whose maker may hear it.
  useEffect(() => {
    if (!wakeWord || active || micMuted) return;
    const throughHub = wakeBy === 'hub';
    const SpeechRec = getSpeechRecognitionCtor();
    if (throughHub ? !supported : !SpeechRec) return;
    let alive = true;
    let triggered = false;
    let standbyLeased = false;
    let standbyRenew: any = null;
    let rec: any = null;
    let stopHub: (() => void) | null = null;

    const dropStandbyLease = (transferToActive = false) => {
      setStandby(false);
      if (standbyRenew) { clearInterval(standbyRenew); standbyRenew = null; }
      if (standbyLeased) {
        standbyLeased = false;
        if (!transferToActive && !activeRef.current && !leasedRef.current) releaseMic();
      }
    };

    void (async () => {
      const lease = await armMic(false);
      if (!alive || activeRef.current || leasedRef.current || micMutedRef.current) {
        if (lease.ok && !activeRef.current && !leasedRef.current) releaseMic();
        return;
      }
      if (lease.ok === false) {
        setError(lease.message);
        setMicHolder(lease.code === 'mic_busy' ? (lease.holder || null) : null);
        setStat('error');
        return;
      }
      standbyLeased = true;
      setError(null);
      setMicHolder(null);
      standbyRenew = setInterval(async () => {
        const again = await armMic(false, true);
        if (again.ok === false && alive && !triggered && !activeRef.current) {
          alive = false;
          if (standbyRenew) { clearInterval(standbyRenew); standbyRenew = null; }
          standbyLeased = false;
          setStandby(false);
          try {
            if (rec) {
              rec.onend = null;
              rec.stop();
            }
          } catch { /* ignore */ }
          stopHub?.();
          setError(again.code === 'mic_busy' ? `The microphone was taken by ${again.holder}.` : again.message);
          setMicHolder(again.code === 'mic_busy' ? (again.holder || null) : null);
          setStat('error');
        }
      }, RENEW_MS);

      if (throughHub) {
        try {
          const can = await apiGet<any>('/api/voice/wake');
          const words = Array.isArray(can?.words) ? can.words : [];
          if (alive && !words.some((row: any) => row?.heard === true)) throw new Error('The hub can hear none of your wake words. Set up the model in Settings, Voice support.');
          const stream = alive ? await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }) : null;
          if (!stream) return;
          if (!alive || activeRef.current || micMutedRef.current) { stream.getTracks().forEach((track) => track.stop()); return; }
          stopHub = listenThroughHub(stream, (end) => {
            if (!alive) return;
            if ('error' in end) { alive = false; dropStandbyLease(); setError(end.error); setStat('error'); return; }
            triggered = true;
            dropStandbyLease(true);
            void startRef.current(end.said ? { initialTranscript: end.said } : undefined);
          });
          setStandby(true);
        } catch (problem: any) {
          if (!alive) return;
          alive = false;
          dropStandbyLease();
          setError(problem?.name === 'NotAllowedError' ? 'Wake-word microphone permission denied' : problem?.message || 'The hub does not answer, so nobody listens for the wake word.');
          setStat('error');
        }
        return;
      }

      try {
        rec = new SpeechRec!();
        rec.continuous = true;
        rec.interimResults = false;
        rec.lang = lang === 'ro' ? 'ro-RO' : 'en-US';
        rec.onresult = (ev: any) => {
          if (!alive || triggered || activeRef.current || micMutedRef.current) return;
          const results = ev && ev.results ? ev.results : [];
          const from = typeof ev?.resultIndex === 'number' ? ev.resultIndex : 0;
          for (let i = from; i < results.length; i++) {
            const alt = results[i] && results[i][0];
            const hit = matchWakePhrase(alt && alt.transcript, configRef.current.wake_words);
            if (hit.triggered) {
              triggered = true;
              try {
                rec.onend = null;
                rec.stop();
              } catch { /* ignore */ }
              dropStandbyLease(true);
              void startRef.current(hit.remainder ? { initialTranscript: hit.remainder } : undefined);
              return;
            }
          }
        };
        rec.onerror = (ev: any) => {
          const code = ev && ev.error;
          if (code === 'not-allowed' || code === 'service-not-allowed') {
            alive = false;
            dropStandbyLease();
            setError('Wake-word microphone permission denied');
            setStat('error');
          }
        };
        rec.onend = () => {
          if (alive && !triggered && standbyLeased && !activeRef.current && !micMutedRef.current) {
            try { rec.start(); } catch { /* browser throttled standby restart */ }
          }
        };
        rec.start();
        setStandby(true);
      } catch {
        dropStandbyLease();
      }
    })();

    return () => {
      alive = false;
      stopHub?.();
      if (rec) {
        try {
          rec.onresult = null;
          rec.onerror = null;
          rec.onend = null;
          rec.stop();
        } catch { /* ignore */ }
      }
      dropStandbyLease();
    };
  }, [wakeWord, wakeBy, active, micMuted, lang, supported]);

  useEffect(() => () => { endThinking(); tonesRef.current?.close(); startGenRef.current++; activeRef.current = false; if (cancelSpeakRef.current) cancelSpeakRef.current(); releaseStream(); }, []);

  return { supported, wakeSupported, caps, status, error, transcript, level, active, micLive, standby, busy, sounding, reading, bargeInterrupted, heardItself, waiting, measured, config, ended, finished, start, stop, finish, discard, refuse, toggle, speak, cancelSpeak, pushSpeakDelta, micHolder, takeOver };
}
