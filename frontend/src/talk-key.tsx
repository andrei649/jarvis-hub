/* H532, T-0.24 · one talk key for every page of the HUD, Cinema and the briefing wall included. Hold it,
   speak, let it go: what was said is sent once and answered. A short press switches the voice conversation
   on, and off again. The chord is the action `voice.talk` of shortcuts.ts: the owner's setting
   `voice.talk_key` for every client, or this browser's own from the Keyboard shortcuts panel.

   It is a key of this page: it does nothing while another program has the focus, or while the cursor is in
   a field. Escape, or losing the focus, throws the recording away. The key opens the microphone only where
   a button would: never while Nerva is muted, and in Cinema, which faces a room, only on a current status
   that says the microphone is on, as the wall's own button. It answers no card and approves nothing. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { defineStrings, pick, type Lang } from './frame/strings';
import { bindings, chordOf, displayChord, matchAction, type Overrides } from './shortcuts';

export const TALK = 'voice.talk';
/** A press shorter than this is a tap. */
export const TAP_MS = 350;
const NOTE_MS = 6000;

export const TALK_KEY_STRINGS = defineStrings({
  en: {
    opening: 'Opening the microphone…', listening: 'Listening. Let go to send, Esc throws it away.',
    handsFree: 'Listening. Press {key} again to end.', working: 'Working out what you said…',
    asked: 'Heard. The answer is in the conversation.', thrown: 'Thrown away. Nothing was sent.', nothing: 'Nothing was heard, so nothing was sent.',
    muted: 'The microphone is muted. Unmute Nerva to talk.', unknown: 'No current status of the microphone, so it stays closed.',
    busy: 'One moment: your last question is not answered yet.', over: 'You said stop: the voice conversation is over.',
  },
  ro: {
    opening: 'Deschid microfonul…', listening: 'Ascult. Eliberează ca să trimiți, Esc renunță.',
    handsFree: 'Ascult. Apasă din nou {key} ca să închei.', working: 'Înțeleg ce ai spus…',
    asked: 'Am auzit. Răspunsul e în conversație.', thrown: 'Am renunțat. Nu s-a trimis nimic.', nothing: 'Nu s-a auzit nimic, deci nu s-a trimis nimic.',
    muted: 'Microfonul e oprit. Pornește sunetul Nervei ca să vorbești.', unknown: 'Nu există o stare actuală a microfonului, deci rămâne închis.',
    busy: 'O clipă: la ultima ta întrebare încă nu s-a răspuns.', over: 'Ai spus stop: conversația vocală s-a încheiat.',
  },
});
type Note = Exclude<keyof typeof TALK_KEY_STRINGS.en, 'handsFree'>;

const FIELD = 'input,textarea,select,[contenteditable]:not([contenteditable="false"])';
const PRESSABLE = 'button,a[href],summary,[role="button"],[role="tab"],[role="menuitem"],[role="option"],[role="switch"],[role="checkbox"],[role="link"]';

/** Whether the element that has the focus wants this key for itself. */
function ownsKey(target: any, chord: string): boolean {
  if (typeof target?.closest !== 'function') return false;
  if (target.isContentEditable || target.closest(FIELD)) return true;
  if (/(^|\+)(mod|alt)\+/.test(chord)) return false;
  // A bare key moves in the transcript, and Space or Enter presses what has the focus.
  return !!target.closest('[role="log"]') || (/(^|\+)(space|enter)$/.test(chord) && !!target.closest(PRESSABLE));
}

type Hold = { at: number; code: string; key: string; mods: string[]; wasOn: boolean; mine: boolean };

/** The key and what to say about it. *room*: Cinema is open, a screen that faces a room. */
export function useTalkKey({ voice, overrides, mic, trusted, room = false, disabled = false, lang }: {
  voice: any; overrides: Overrides; mic: unknown; trusted: boolean; room?: boolean; disabled?: boolean; lang: Lang;
}): string | null {
  const s = pick(TALK_KEY_STRINGS, lang);
  const [held, setHeld] = useState(false);
  const [mine, setMine] = useState(false);           // the key began the conversation that goes on
  const [note, setNote] = useState<Note | null>(null);
  const hold = useRef<Hold | null>(null);
  const tail = useRef<Hold | null>(null);            // the hold that is over: its key may be down still, and repeat
  const sent = useRef(false);                        // the key was let go: whatever is heard counts
  const again = useRef(false);                       // what goes on is ended only to begin anew
  const refused: Note | null = mic === 'off' ? 'muted' : room && !(trusted && mic === 'on') ? 'unknown' : null;
  const now = useRef<any>(null);
  now.current = { voice, overrides, refused, disabled };

  const end = () => { tail.current = hold.current ?? tail.current; hold.current = null; setHeld(false); };
  const press = (e: KeyboardEvent) => {
    const { voice: v, refused: why } = now.current;
    const waits = !!v.active && !!v.busy;
    hold.current = { at: Date.now(), code: e.code || '', key: String(e.key || '').toLowerCase(), wasOn: !!v.active, mine: !why && !waits,
      mods: [e.ctrlKey && 'control', e.metaKey && 'meta', e.altKey && 'alt', e.shiftKey && 'shift'].filter(Boolean) as string[] };
    sent.current = false; again.current = !!v.active && !waits;
    // An answer that is being read is silenced; nothing is recorded while the last question waits.
    if ((why || waits) && v.reading) v.cancelSpeak();
    if (why || waits) { setNote(why || 'busy'); return; }
    setNote(null); setHeld(true); setMine(true);
    void v.start({ hold: true });
  };
  const release = () => {
    const was = hold.current; if (!was) return;
    end();
    const { voice: v, refused: why } = now.current;
    if (Date.now() - was.at < TAP_MS) {
      if (was.wasOn) { v.stop(); setMine(false); setNote(null); return; }
      if (!was.mine || why) return;
      again.current = true;
      v.stop(true); void v.start();
      return;
    }
    if (was.mine) { sent.current = !!v.active; v.finish(); }     // before the microphone opened nothing was recorded
  };
  /** Not a letting go: what was recorded is thrown away. */
  const cut = useCallback(() => {
    const was = hold.current; if (!was) return;
    end();
    if (!was.mine) return;
    now.current.voice.stop(); setMine(false); setNote('thrown');
  }, []);
  const latest = useRef({ press, release }); latest.current = { press, release };

  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      const { overrides: mineToo, disabled: off, voice: v } = now.current;
      const taken = () => { e.preventDefault(); e.stopImmediatePropagation(); };
      if (hold.current) {
        if (e.key === 'Escape') { taken(); cut(); }                       // and no page behind it closes
        else if (e.repeat || String(e.key || '').toLowerCase() === hold.current.key) taken();
        return;
      }
      // Ctrl let go before the letter: what repeats now is spelled "m", which is another key of the page.
      if (e.repeat && tail.current && (e.code ? e.code === tail.current.code : String(e.key || '').toLowerCase() === tail.current.key)) { taken(); return; }
      if (!e.repeat) tail.current = null;
      if (e.key === 'Escape' && sent.current && v?.status === 'transcribing') {     // let go, and not a question yet
        taken(); sent.current = false; v.stop(); setMine(false); setNote('thrown');
        return;
      }
      if (off || !v || e.repeat) return;
      const action = matchAction(e, bindings(mineToo), 'global');
      if (action?.id !== TALK || ownsKey(e.target, action.current)) return;
      taken();
      latest.current.press(e);
    };
    // Any key of the chord let go ends the hold: a Mac reports no key-up of a letter while ⌘ is down.
    const up = (e: KeyboardEvent) => {
      const was = hold.current; if (!was) return;
      const key = String(e.key || '').toLowerCase();
      if (!((was.code && e.code === was.code) || key === was.key || was.mods.includes(key))) return;
      e.preventDefault(); e.stopImmediatePropagation();
      latest.current.release();
    };
    const away = () => { if (document.visibilityState === 'hidden') cut(); };
    window.addEventListener('keydown', down, true);
    window.addEventListener('keyup', up, true);
    window.addEventListener('blur', cut);
    document.addEventListener('visibilitychange', away);
    return () => {
      window.removeEventListener('keydown', down, true);
      window.removeEventListener('keyup', up, true);
      window.removeEventListener('blur', cut);
      document.removeEventListener('visibilitychange', away);
      cut();
    };
  }, [cut]);

  // The microphone may not be used any more, or the shortcuts panel opened: as if the button were taken away.
  useEffect(() => {
    if (!refused && !disabled) return;
    if (hold.current?.mine) { cut(); if (refused) setNote(refused); return; }
    if (refused && mine && !sent.current && now.current.voice?.active) { now.current.voice.stop(); setMine(false); setNote(refused); }
  }, [refused, disabled, mine, cut]);

  // The conversation is over: say how, when it was not with an answer.
  const active = !!voice?.active, failed = voice?.error || '', ended = !!voice?.ended, finished = voice?.finished || 0, heard = voice?.transcript || '';
  const wasActive = useRef(false), wasFinished = useRef(finished);
  useEffect(() => {
    if (active && !wasActive.current) again.current = false;
    if ((wasActive.current && !active && !again.current) || finished !== wasFinished.current) {
      // Still held: the recording ended by itself, and nothing listens to the key any more.
      if (ended) setNote('over');
      else if (mine && (held || sent.current) && !heard && !failed) setNote('nothing');
      end(); sent.current = false;          // Escape is the page's again
      if (!failed) setMine(false);
    }
    wasActive.current = active; wasFinished.current = finished;
  }, [active, finished, ended, mine, held, heard, failed]);
  useEffect(() => {
    if (held || active || !(note || failed)) return undefined;
    const timer = setTimeout(() => { setNote(null); setMine(false); }, NOTE_MS);
    return () => clearTimeout(timer);
  }, [note, failed, held, active]);

  if (note) return s[note];
  if (!mine || !voice) return null;
  if (failed) return String(failed);
  if (held) return voice.micLive ? s.listening : s.opening;
  if (voice.status === 'transcribing') return s.working;
  if (voice.busy || voice.reading) return s.asked;
  if (!active) return null;
  return voice.status === 'listening' && !sent.current ? s.handsFree.replace('{key}', displayChord(chordOf(overrides, TALK))) : null;
}

/** What the key does, over whatever page is open. It never holds the words that were said: a screen can face a room. */
export function TalkNote({ text }: { text: string | null }) {
  return (
    <div role="status" aria-live="polite" data-talk-note={text ? 'shown' : 'empty'}
      style={!text ? { position: 'fixed' } : { position: 'fixed', zIndex: 94, left: '50%', bottom: 24, transform: 'translateX(-50%)', maxWidth: 'min(520px, calc(100vw - 48px))',
        padding: '8px 14px', background: 'var(--void-2)', color: 'var(--ink)', border: '1px solid var(--accent-light)', borderRadius: 'var(--radius)',
        boxShadow: 'var(--n-shadow-2)', fontSize: 'var(--n-fs-meta)', pointerEvents: 'none', overflowWrap: 'anywhere' }}>{text}</div>
  );
}
