import React, { useEffect, useState } from 'react';
import { apiFetchOnce } from '../api/client';
import type { WorkshopBoard, WorkshopContextRef } from './types';

export type GalaxyNote = { relPath: string; title: string; body: string };

export async function readNote(id: string, signal?: AbortSignal): Promise<GalaxyNote> {
  if (!/^[0-9a-f]{64}$/.test(id)) throw new Error('Invalid Galaxy note ID');
  const res = await apiFetchOnce('/api/os/brain/note?workshopId=' + id, { signal });
  if (!res.ok) throw new Error('Note unavailable');
  const note = await res.json();
  if (note?.ok !== true || typeof note.relPath !== 'string' || !note.relPath ||
      typeof note.title !== 'string' || typeof note.body !== 'string') throw new Error('Invalid note');
  return { relPath: note.relPath, title: note.title, body: note.body.replace(/\r\n?/g, '\n') };
}

const lengthOf = (text: string) => Array.from(text).length;

export function GalaxySource({ board, busy, ro, attach }: {
  board: WorkshopBoard | null; busy: boolean; ro: boolean;
  attach: (entry: WorkshopContextRef) => Promise<boolean>;
}) {
  const [id, setId] = useState(() => /^#galaxy-note=([0-9a-f]{64})$/.exec(location.hash)?.[1]);
  const [note, setNote] = useState<GalaxyNote | null>(null);
  const [excerpt, setExcerpt] = useState('');
  const [status, setStatus] = useState<'loading' | 'ready' | 'changed' | 'unavailable'>('loading');
  const [checking, setChecking] = useState(false);
  const [turn, setTurn] = useState(0);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    readNote(id, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      setNote(value);
      setExcerpt(value.body);
      setStatus('ready');
    }).catch(() => { if (!controller.signal.aborted) setStatus('unavailable'); });
    return () => controller.abort();
  }, [id, turn]);

  if (!id) return null;
  const refs = board?.context_refs ?? [];
  const count = lengthOf(excerpt);
  const part = excerpt !== note?.body;
  const total = refs.reduce((sum, item) => sum + lengthOf(item.excerpt || ''), count);
  const problem = !note ? '' :
    lengthOf(note.relPath) > 260 ? (ro ? 'Calea notei depășește 260 de caractere.' : 'The note path exceeds 260 characters.') :
    !excerpt.trim() || count > 8000 ? (ro ? 'Selectează un pasaj de cel mult 8.000 de caractere.' : 'Select a passage of up to 8,000 characters.') :
    refs.length >= 24 || total > 24000 ? (ro ? 'Planșa acceptă 24 de surse și 24.000 de caractere în total.' : 'A board holds up to 24 sources and 24,000 characters in total.') :
    refs.some(item => item.kind === 'vault' && item.ref === note.relPath && item.excerpt === excerpt)
      ? (ro ? 'Acest pasaj este deja pe planșă.' : 'This passage is already attached.') : '';

  function dismiss() {
    if (location.hash === '#galaxy-note=' + id) history.replaceState(history.state, '', location.pathname + location.search);
    setNote(null);
    setExcerpt('');
    setId(undefined);
  }

  async function confirm() {
    if (!id || !note || !board || busy || checking || problem) return;
    setChecking(true);
    try {
      let current: GalaxyNote;
      try { current = await readNote(id); }
      catch {
        setNote(null);
        setExcerpt('');
        setStatus('unavailable');
        return;
      }
      if (current.body !== note.body || current.title !== note.title || current.relPath !== note.relPath) {
        setNote(current);
        setExcerpt('');
        setStatus('changed');
        return;
      }
      if (await attach({ kind: 'vault', ref: note.relPath, galaxy_id: id,
        label: Array.from(note.title || note.relPath).slice(0, 120).join(''), excerpt })) dismiss();
    } finally { setChecking(false); }
  }

  return <section className="n-ws__composer" aria-label="Nerva Galaxy">
    <strong>{ro ? 'Sursă din Galaxy' : 'Source from Galaxy'}</strong>
    {status === 'loading' && <p role="status">{ro ? 'Deschid nota…' : 'Opening note…'}</p>}
    {status === 'unavailable' && <p role="alert">{ro ? 'Nota nu este disponibilă. Redeschide-o din Galaxy.' : 'The note is unavailable. Reopen it from Galaxy.'}</p>}
    {status === 'unavailable' && <button type="button" className="n-btn" onClick={() => { setStatus('loading'); setTurn(turn + 1); }}>
      {ro ? 'Încearcă din nou' : 'Try again'}</button>}
    {status === 'changed' && <p role="alert">{ro ? 'Nota s-a modificat. Verifică noua versiune și selectează din nou pasajul.' : 'The note changed. Review the new version and select the passage again.'}</p>}
    {note && <>
      <strong style={{ overflowWrap: 'anywhere' }}>{note.relPath}</strong>
      <p>{ro ? 'Selectează un pasaj sau atașează nota întreagă. Planșa păstrează o copie. AI-ul o poate folosi la următoarea cerere.' :
        'Highlight a passage or attach the whole note. The board saves a copy. The AI can use it on your next request.'}</p>
      <textarea className="n-field" style={{ width: '100%', boxSizing: 'border-box' }} rows={7} readOnly
        aria-label={ro ? 'Textul notei din Galaxy' : 'Galaxy note text'} value={note.body}
        onSelect={event => {
          if (checking) return;
          const { selectionStart, selectionEnd } = event.currentTarget;
          if (selectionEnd > selectionStart) {
            setExcerpt(note.body.slice(selectionStart, selectionEnd));
            setStatus('ready');
          }
        }} />
      {part && excerpt && <pre className="n-ws-pre">{excerpt}</pre>}
      {part && lengthOf(note.body) <= 8000 && <button type="button" className="n-btn" disabled={checking}
        onClick={() => { setExcerpt(note.body); setStatus('ready'); }}>
        {ro ? 'Folosește nota întreagă' : 'Use whole note'}
      </button>}
      <small role="status">{count} / 8,000 · {ro ? 'Alege sau creează planșa de mai jos.' : 'Choose or create the board below.'}</small>
      {problem && <p role="status">{problem}</p>}
    </>}
    <div className="n-ws__composerrow">
      {note && board && <button type="button" className="n-btn n-btn--primary" disabled={busy || checking || !!problem} onClick={confirm}>
        {ro ? (part ? 'Atașează selecția la ' : 'Atașează nota la ') : (part ? 'Attach selection to ' : 'Attach note to ')}{board.title}
      </button>}
      <button type="button" className="n-btn" disabled={checking} onClick={dismiss}>{ro ? 'Renunță la notă' : 'Dismiss note'}</button>
    </div>
  </section>;
}
