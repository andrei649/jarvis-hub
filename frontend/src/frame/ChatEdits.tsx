/* File edits without asking, in one chat and one folder, for a while (H066, H192), in the frame
   of every page (frame/Notices.tsx region, frame/Frame.tsx). Glance and the floating window have no
   frame and sign nothing: they draw it with `signs={false}`, only what runs, with its Stop.

   What it shows is the hub's own answer (GET /api/permissions/chat-edits), never what this tab
   last did:

     running     the folder, the chat, what is covered, when it ends and how long is left, with
                 Stop. One click: ending a permission asks for nothing. A running one that is not
                 used now (a stricter approval mode, a chat that read text from outside) says why.
     waiting     the request in full with the typed signature its tier takes in the docket too
                 (docket/phrases.ts), and Decline. Asking grants nothing.
     the form    opened from the composer's Options (openChatEditsForm): a folder the hub offers or
                 one typed in full, and 15, 30 or 60 minutes. When the chat may not ask, the form
                 is the reason and what to do instead.

   The time left is counted from the hub's clock (`now` in the answer), so a page on a machine
   whose clock is wrong still counts right. At the end the hub is asked again; the line goes when
   the hub says so. Nothing is drawn in demo mode or when there is nothing to say. */
import React, { useEffect, useId, useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { ConfirmAction } from '../confirm';
import { phraseWord, PHRASE_STRINGS } from '../docket/phrases';
import { refusalReason } from '../panel-kit';
import { useChatEdits } from '../signals/hooks';
import type { ChatEditsActive, ChatEditsWaiting } from '../signals/wire';
import { Mark, clockTime } from './kit';
import { CHAT_EDITS_STRINGS } from './frame-strings';
import { fmt, pick, plural, type Lang } from './strings';
import './frame.css';

const OPEN_EVENT = 'nerva:chat-edits-form';
/** Opens the form in the frame of this window (the composer's Options). */
export function openChatEditsForm(): void { window.dispatchEvent(new Event(OPEN_EVENT)); }

const BUTTON = 'n-btn n-btn--sm n-btn--quiet';
const TICK_MS = 1_000;

/** "12 min left", rounded up; under a minute in words. */
export function timeLeft(ms: number, lang: Lang): string {
  const s = pick(CHAT_EDITS_STRINGS, lang);
  return ms < 60_000 ? s.lastMinute : fmt(s.left, { minutes: Math.ceil(ms / 60_000) });
}

interface HubAnswer { ok?: unknown; reason?: unknown; message?: unknown; status?: unknown; applied?: unknown }
/** The hub's reason in the owner's language, else its own sentence, else its code. */
function refusalWords(answer: HubAnswer | null, s: Readonly<Record<string, unknown>>): string {
  const known = s[`no_${answer?.reason}`];
  if (typeof known === 'string') return known;
  if (typeof answer?.message === 'string' && answer.message.trim()) return answer.message.trim();
  return refusalReason({ body: answer }, String(s.noReason));
}

/** A card that still waits for the owner (one put off in the inbox does too). */
const awaitsAnswer = (task: ChatEditsWaiting) => ['blocked', 'deferred', 'proposed'].includes(task.status);
const chatNamed = (item: { chat: string; sessionId: string }) => item.chat || item.sessionId;

export function ChatEdits({ lang, demo = false, sessionId, signs = true }: {
  lang: Lang; demo?: boolean; sessionId?: string | null;
  /** False where nothing is asked for or approved (Glance, the floating window). */
  signs?: boolean;
}) {
  const s = pick(CHAT_EDITS_STRINGS, lang);
  const reading = useChatEdits(sessionId || '', { demo });
  const { value, lastGoodAt, refresh } = reading;
  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [clock, setClock] = useState(() => Date.now());

  useEffect(() => {
    if (demo || !signs) return undefined;
    const open = () => { setProblem(null); setFormOpen(true); void refresh(); };
    window.addEventListener(OPEN_EVENT, open);
    return () => window.removeEventListener(OPEN_EVENT, open);
  }, [demo, signs, refresh]);
  useEffect(() => { setFormOpen(false); setProblem(null); }, [sessionId]);

  const running = value && lastGoodAt !== null ? value.active : [];
  const endsAt = (item: ChatEditsActive) => (lastGoodAt ?? 0) + (item.expiresAt - (value?.now ?? 0)) * 1000;
  const nextEnd = running.length ? Math.min(...running.map(endsAt)) : null;
  useEffect(() => {
    if (nextEnd === null) return undefined;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), TICK_MS);
    const end = window.setTimeout(() => { void refresh(); }, Math.max(0, nextEnd - Date.now()) + 250);
    return () => { window.clearInterval(timer); window.clearTimeout(end); };
  }, [nextEnd, refresh]);

  /** One write, then the hub's own state again. False when the hub refused it, or took the
   *  approval and its permission rules then refused to write it. */
  const send = async (path: string, body: unknown, refused: string): Promise<boolean> => {
    setBusy(true);
    setProblem(null);
    try {
      const answer = await apiPost<HubAnswer | null>(path, body, { accept: () => true });
      const settled = answer?.status === 'done' || answer?.status === 'failed';
      const taken = answer?.ok === true && !(settled && answer.applied === false);
      if (!taken) setProblem(fmt(refused, { reason: refusalWords(answer, s) }));
      return taken;
    } catch (err) {
      setProblem(fmt(refused, { reason: refusalReason(err, s.noReason) }));
      return false;
    } finally {
      try { await refresh(); } catch { /* the reading says what is known */ }
      setBusy(false);
    }
  };
  const decide = (task: ChatEditsWaiting, action: 'accept' | 'reject') =>
    send(`/api/permissions/chat-edits/${task.taskId}/decision`, { action }, action === 'accept' ? s.notApproved : s.notDeclined);

  const waiting = signs ? value?.waiting ?? [] : [];
  if (demo || (!running.length && !waiting.length && !formOpen && !problem)) return null;
  const old = reading.state !== 'live' && reading.state !== 'empty';
  return (
    <div className="n-notices" data-frame="chat-edits" role="region" aria-label={s.region}>
      {running.map((item) => {
        const left = endsAt(item) - clock;
        return (
          <div key={item.id} className="n-notice" data-notice="chat-edits" data-paused={item.paused ?? undefined}>
            <Mark kind="attn" size="sm" lang={lang} />
            <div className="n-notice__text">
              <p>{fmt(s.running, { folder: item.folder, chat: chatNamed(item) })}{' '}
                <span role="timer" data-chat-edits="left">{left > 0
                  ? fmt(s.until, { time: clockTime(endsAt(item)), left: timeLeft(left, lang) }) : s.ending}</span></p>
              {item.paused && <p className="n-notice__lead">{s[`paused_${item.paused}`]}</p>}
              {old && <p className="n-notice__lead">{fmt(s.old, { time: clockTime(lastGoodAt!) })}</p>}
              {signs && <p className="n-notice__list">{s.stillAsks}</p>}
            </div>
            <span className="n-notice__acts">
              <button type="button" className={BUTTON} disabled={busy} aria-label={fmt(s.stopLabel, { folder: item.folder, chat: chatNamed(item) })}
                onClick={() => { void send(`/api/permissions/${encodeURIComponent(item.id)}/revoke`, {}, s.notStopped); }}>{s.stop}</button>
            </span>
          </div>
        );
      })}
      {waiting.map((task) => (
        <div key={task.taskId} className="n-notice" data-notice="chat-edits-waiting" role="status">
          <Mark kind="seal-open" size="sm" lang={lang} />
          <div className="n-notice__text">
            <p>{fmt(s.asks, { folder: task.folder, chat: chatNamed(task), time: plural(lang, s.minutes, task.minutes) })}</p>
            <p className="n-notice__list">{awaitsAnswer(task) ? s.stillAsks : s.applying}</p>
          </div>
          {awaitsAnswer(task) && <span className="n-notice__acts">
            <ConfirmAction tier={3} plain enterConfirms={false} repeatConfirms={false} disabled={busy}
              phrase={pick(PHRASE_STRINGS, lang)[phraseWord('permission.grant')]} label={s.approve} armedLabel={s.approve}
              ariaLabel={fmt(s.approveLabel, { folder: task.folder })} cancelLabel={s.cancel}
              prompt={fmt(s.typeToApprove, { phrase: pick(PHRASE_STRINGS, lang)[phraseWord('permission.grant')] })}
              inputLabel={fmt(s.typeToApprove, { phrase: pick(PHRASE_STRINGS, lang)[phraseWord('permission.grant')] })}
              className={BUTTON} onConfirm={() => decide(task, 'accept')} />
            <button type="button" className={BUTTON} disabled={busy} aria-label={fmt(s.declineLabel, { folder: task.folder })}
              onClick={() => { void decide(task, 'reject'); }}>{s.decline}</button>
          </span>}
        </div>
      ))}
      {formOpen && <ChatEditsForm lang={lang} busy={busy} offer={value?.offer ?? null}
        onClose={() => setFormOpen(false)}
        onAsk={async (folder, minutes) => {
          if (await send('/api/permissions/chat-edits', { session_id: sessionId || '', folder, minutes }, s.notAsked)) setFormOpen(false);
        }} />}
      {problem && (
        <div className="n-notice n-notice--alarm" data-notice="chat-edits-problem" role="alert">
          <Mark kind="problem" size="sm" lang={lang} />
          <div className="n-notice__text"><p>{problem}</p></div>
          <span className="n-notice__acts"><button type="button" className={BUTTON} onClick={() => setProblem(null)}>{s.close}</button></span>
        </div>
      )}
    </div>
  );
}

type Offer = NonNullable<ReturnType<typeof useChatEdits>['value']>['offer'];

function ChatEditsForm({ lang, busy, offer, onAsk, onClose }: {
  lang: Lang; busy: boolean; offer: Offer | null; onAsk: (folder: string, minutes: number) => Promise<void>; onClose: () => void;
}) {
  const s = pick(CHAT_EDITS_STRINGS, lang);
  const [folder, setFolder] = useState('');
  const [minutes, setMinutes] = useState<number | null>(null);
  const list = useId();
  const first = useRef<HTMLDivElement>(null);
  const available = !!offer?.available;
  // The menu that opened it closed: the form takes the focus, on its first field once there is one.
  useEffect(() => { (first.current?.querySelector('input') ?? first.current)?.focus(); }, [available]);
  const chosen = minutes ?? offer?.minutes[0] ?? null;
  return (
    <div ref={first} className="n-notice" data-notice="chat-edits-form" role="group" aria-label={s.formTitle} tabIndex={-1}
      onKeyDown={(event) => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); } }}>
      <Mark kind="here" size="sm" lang={lang} />
      {!offer || !available ? (
        <>
          <div className="n-notice__text"><p>{offer ? refusalWords(offer, s) : s.checking}</p></div>
          <span className="n-notice__acts"><button type="button" className={BUTTON} onClick={onClose}>{s.close}</button></span>
        </>
      ) : (
        <form className="n-notice__text n-chatedits__form" onSubmit={(event) => {
          event.preventDefault();
          if (folder.trim() && chosen && !busy) void onAsk(folder.trim(), chosen);
        }}>
          <p>{s.formLead}</p>
          <label>{s.folder}{' '}<input className="n-chatedits__folder" list={list} value={folder} maxLength={300} required
            onChange={(event) => setFolder(event.target.value)} /></label>
          <datalist id={list}>{offer.folders.map((path) => <option key={path} value={path} />)}</datalist>
          <label>{s.howLong}{' '}<select value={chosen ?? ''} onChange={(event) => setMinutes(Number(event.target.value))}>
            {offer.minutes.map((n) => <option key={n} value={n}>{plural(lang, s.minutes, n)}</option>)}
          </select></label>
          <button type="submit" className={BUTTON} disabled={busy || !folder.trim()}>{s.ask}</button>
          <button type="button" className={BUTTON} onClick={onClose}>{s.cancel}</button>
        </form>
      )}
    </div>
  );
}
