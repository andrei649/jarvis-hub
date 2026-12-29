/* ReviseTurn: go back to one message of the conversation (H194): put it another way, or have it
   answered again. The hub copies what came before it and the owner goes on in the copy, so the
   first version is never lost; this panel says that, and says when the first answer used tools,
   because what they did is not undone. It sends nothing by itself. */
import React, { useEffect, useId, useRef, useState } from 'react';
import { fmt } from '../../frame/strings';
import { turnEventWords } from './turn-events';

/** What the hub accepts as one chat message (ChatRequest.message), in characters. */
const LIMIT = 4096;
const COMMAND = /^\/[A-Za-z][\w-]*(?:@\w+)?(?:\s|$)/;

export interface ReviseTurnProps {
  /** The message to put another way; absent: the same message is answered again. */
  text?: string;
  /** The first answer used tools or asked for an approval. */
  acted: boolean;
  lang: string;
  /** Goes back and sends; resolves with what went wrong, or null when it is on its way. */
  onRevise: (text: string | null) => Promise<string | null>;
  onClose: () => void;
}

export function ReviseTurn({ text, acted, lang, onRevise, onClose }: ReviseTurnProps) {
  const e = turnEventWords(lang);
  const editing = text !== undefined;
  const [draft, setDraft] = useState(text ?? '');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const field = useRef<HTMLTextAreaElement>(null), go = useRef<HTMLButtonElement>(null), mounted = useRef(true);
  const helpId = useId(), problemId = useId();
  useEffect(() => {
    mounted.current = true;
    (field.current ?? go.current)?.focus();
    return () => { mounted.current = false; };
  }, []);
  const over = Array.from(draft.trim()).length - LIMIT;
  const why = !editing ? null : over > 0 ? fmt(e.over, { n: over }) : COMMAND.test(draft.trim()) ? e.command : null;
  const send = async () => {
    if (busy || why || (editing && !draft.trim())) return;
    setBusy(true); setProblem(null);
    const wrong = await onRevise(editing ? draft.trim() : null).catch(() => e.failed);
    if (!mounted.current) return;
    setBusy(false);
    if (wrong) setProblem(wrong); else onClose();
  };
  const said = why ?? problem;
  return (
    <div className="n-revise" role="group" aria-label={editing ? e.edit : e.regenerate} data-revise={editing ? 'edit' : 'again'}
      onKeyDown={event => { if (event.key === 'Escape' && !busy) { event.stopPropagation(); onClose(); } }}>
      {editing && <textarea ref={field} className="n-textarea" rows={Math.min(8, Math.max(2, draft.split('\n').length))} value={draft}
        aria-label={e.editLabel} aria-describedby={said ? problemId : helpId} readOnly={busy} onChange={event => setDraft(event.target.value)} />}
      <p id={helpId}>{e.keeps}{acted ? ` ${e.acted}` : ''}</p>
      {said && <p id={problemId} role="alert">{said}</p>}
      <div className="n-revise__acts">
        <button ref={go} type="button" className="n-btn n-btn--sm" disabled={busy || !!why || (editing && !draft.trim())}
          onClick={() => { void send(); }}>{busy ? e.sending : editing ? e.send : e.askAgain}</button>
        <button type="button" className="n-btn n-btn--sm n-btn--quiet" disabled={busy} onClick={onClose}>{e.cancel}</button>
      </div>
    </div>
  );
}
