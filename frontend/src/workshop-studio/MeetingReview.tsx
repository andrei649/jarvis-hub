import React, { useEffect, useRef, useState } from 'react';
import { apiFetchOnce } from '../api/client';
import { onOwnerSession, ownerSession } from '../api/owner-session';
import type { WorkshopBoard } from './types';

type Kind = 'decision' | 'action';
type Suggestion = { kind: Kind; text: string; assignee: string; line: number; quote: string };
type ReviewItem = Suggestion & { selected: boolean; key: number };
type Preview = { ok: true; items: Suggestion[]; truncated: boolean; suspicious: boolean };

const MAX_TRANSCRIPT = 200_000;
const MAX_FILE_BYTES = 1_000_000;
const lengthOf = (value: string) => Array.from(value).length;

function parsePreview(value: unknown): Preview {
  const data = value as Partial<Preview> | null;
  if (!data || data.ok !== true || !Array.isArray(data.items) || data.items.length > 100 ||
      typeof data.truncated !== 'boolean' || typeof data.suspicious !== 'boolean' ||
      !data.items.every(item => item && (item.kind === 'decision' || item.kind === 'action') &&
        typeof item.text === 'string' && lengthOf(item.text) <= MAX_TRANSCRIPT &&
        typeof item.assignee === 'string' && lengthOf(item.assignee) <= MAX_TRANSCRIPT &&
        Number.isSafeInteger(item.line) && item.line > 0 &&
        typeof item.quote === 'string' && lengthOf(item.quote) <= MAX_TRANSCRIPT)) {
    throw new Error('Invalid meeting preview');
  }
  return data as Preview;
}

function markdownText(value: string): string {
  return value.replace(/[\r\n\u0000-\u001f\u007f]+/g, ' ').trim()
    .replace(/[\\`*_\[\]<>]/g, '\\$&');
}

function meetingMarkdown(items: ReviewItem[], ro: boolean): string {
  const sections: string[] = [];
  for (const [kind, heading] of [['decision', ro ? 'Decizii' : 'Decisions'], ['action', ro ? 'Acțiuni' : 'Actions']] as const) {
    const rows = items.filter(item => item.selected && item.kind === kind && item.text.trim());
    if (rows.length) sections.push(`## ${heading}\n${rows.map(item =>
      `- ${kind === 'action' ? '[ ] ' : ''}${markdownText(item.text)}${item.assignee.trim() ? ` — ${ro ? 'Responsabil' : 'Owner'}: ${markdownText(item.assignee)}` : ''}`
    ).join('\n')}`);
  }
  return sections.join('\n\n');
}

export function MeetingReview({ board, ro, busy, save }: {
  board: WorkshopBoard; ro: boolean; busy: boolean;
  save: (title: string, content: string, expectedUpdatedAt: number) => Promise<boolean>;
}) {
  const [transcript, setTranscript] = useState('');
  const defaultTitle = ro ? 'Rezumatul ședinței' : 'Meeting review';
  const [title, setTitle] = useState(defaultTitle);
  const [items, setItems] = useState<ReviewItem[]>([]);
  const [checking, setChecking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [warnings, setWarnings] = useState({ truncated: false, suspicious: false });
  const [acknowledged, setAcknowledged] = useState(false);
  const [message, setMessage] = useState('');
  const epoch = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const savingRef = useRef(false);
  const nextKey = useRef(0);
  const ownerKey = useRef(ownerSession()?.signed_in ? `in:${ownerSession()?.csrf || ''}` : 'out');

  useEffect(() => {
    epoch.current++;
    controller.current?.abort();
    setTranscript(''); setItems([]); setWarnings({ truncated: false, suspicious: false });
    setAcknowledged(false); setChecking(false); setSaving(false); setMessage('');
    savingRef.current = false;
    setTitle(defaultTitle);
    return () => { epoch.current++; controller.current?.abort(); };
  }, [board.id]);

  useEffect(() => onOwnerSession(session => {
    const key = session?.signed_in ? `in:${session.csrf || ''}` : 'out';
    if (key === ownerKey.current) return;
    ownerKey.current = key;
    changeTranscript('');
    setTitle(defaultTitle);
    setSaving(false);
    savingRef.current = false;
  }), []);

  function changeTranscript(value: string) {
    epoch.current++;
    controller.current?.abort();
    setTranscript(value);
    setItems([]);
    setWarnings({ truncated: false, suspicious: false });
    setAcknowledged(false);
    setChecking(false);
    setMessage('');
  }

  async function loadFile(file?: File) {
    if (!file) return;
    changeTranscript('');
    const request = epoch.current;
    if (file.size > MAX_FILE_BYTES) {
      setMessage(ro ? 'Alege un fișier text sub 1 MB.' : 'Choose a text file under 1 MB.');
      return;
    }
    try {
      const value = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      if (request !== epoch.current) return;
      if (value.includes('\0') || lengthOf(value) > MAX_TRANSCRIPT) throw new Error('invalid text');
      setTranscript(value);
    } catch {
      if (request === epoch.current) setMessage(ro ? 'Fișierul trebuie să conțină text UTF-8 valid, cel mult 200.000 de caractere.' :
        'Use valid UTF-8 text with at most 200,000 characters.');
    }
  }

  async function preview() {
    if (busy || checking || savingRef.current) return;
    if (!transcript.trim() || lengthOf(transcript) > MAX_TRANSCRIPT || transcript.includes('\0')) {
      setMessage(ro ? 'Introdu cel mult 200.000 de caractere de text.' : 'Enter up to 200,000 characters of text.');
      return;
    }
    const request = ++epoch.current;
    const abort = new AbortController();
    controller.current?.abort();
    controller.current = abort;
    setChecking(true); setMessage(''); setItems([]);
    setWarnings({ truncated: false, suspicious: false }); setAcknowledged(false);
    try {
      const response = await apiFetchOnce('/api/workshop/transcript/preview', {
        method: 'POST', body: { transcript }, signal: abort.signal,
      });
      if (!response.ok) throw new Error('preview refused');
      const result = parsePreview(await response.json());
      if (request !== epoch.current || abort.signal.aborted) return;
      setItems(result.items.map(item => ({ ...item, selected: false, key: ++nextKey.current })));
      setWarnings({ truncated: result.truncated, suspicious: result.suspicious });
      if (!result.items.length) setMessage(ro ? 'Nu s-au găsit sugestii. Poți adăuga manual.' : 'No suggestions found. You can add items manually.');
    } catch {
      if (request === epoch.current && !abort.signal.aborted) setMessage(ro ? 'Nu am putut previzualiza. Încearcă din nou.' : 'Could not preview. Try again.');
    } finally {
      if (request === epoch.current) { setChecking(false); controller.current = null; }
    }
  }

  function update(key: number, patch: Partial<ReviewItem>) {
    setItems(current => current.map(item => item.key === key ? { ...item, ...patch } : item));
    setMessage('');
  }

  function add(kind: Kind) {
    setItems(current => [...current, { key: ++nextKey.current, kind, text: '', assignee: '', line: 0, quote: '', selected: true }]);
    setMessage('');
  }

  const content = meetingMarkdown(items, ro);
  const titleLength = lengthOf(title.trim());
  const contentLength = lengthOf(content);
  const needsAck = warnings.truncated || warnings.suspicious;
  const missingText = items.some(item => item.selected && !item.text.trim());
  const canSave = !missingText && !busy && !checking && !saving && titleLength > 0 && titleLength <= 140 &&
    contentLength > 0 && contentLength <= 64_000 && (!needsAck || acknowledged);

  async function saveReview() {
    if (!canSave || savingRef.current) return;
    savingRef.current = true;
    setSaving(true); setMessage('');
    const request = epoch.current;
    try {
      const accepted = await save(title.trim(), content, board.updated_at);
      if (request !== epoch.current) return;
      if (!accepted) throw new Error('save refused');
      changeTranscript('');
      setTitle(defaultTitle);
      setSaving(false);
      setMessage(ro ? 'Rezumatul a fost salvat pe planșă.' : 'Meeting review saved to the board.');
    } catch {
      if (request === epoch.current) setMessage(ro ? 'Nu s-a salvat. Reîncarcă planșa și verifică înainte de a încerca din nou.' :
        'Not saved. Reload the board and review before retrying.');
    } finally {
      savingRef.current = false;
      if (request === epoch.current) setSaving(false);
    }
  }

  return <details className="n-ws__composer" aria-label={ro ? 'Revizuire ședință' : 'Meeting review'}>
    <summary>{ro ? 'Revizuiește notițele ședinței' : 'Review meeting notes'}</summary>
    <div className="n-ws-review">
    <p>{ro ? 'Nerva caută local decizii și sarcini formulate explicit în română sau engleză. Verifică sugestiile și adaugă ce lipsește. Doar rândurile bifate ajung pe planșă.' :
      'Nerva looks locally for explicit decisions and assignments in English or Romanian. Review the suggestions and add anything it missed. Only checked items go on the board.'}</p>
    <label>{ro ? 'Textul ședinței' : 'Meeting text'}
      <textarea className="n-field" style={{ width: '100%', boxSizing: 'border-box' }} rows={7}
        value={transcript} onChange={event => changeTranscript(event.target.value)} disabled={busy || saving}
        aria-label={ro ? 'Textul ședinței' : 'Meeting text'} />
    </label>
    <label>{ro ? 'Sau deschide un fișier text UTF-8' : 'Or open a UTF-8 text file'}
      <input type="file" accept=".txt,text/plain" disabled={busy || saving} onChange={event => {
        const file = event.target.files?.[0]; event.target.value = ''; void loadFile(file);
      }} />
    </label>
    <small>{ro ? 'Maximum 200.000 de caractere și 1 MB.' : 'Up to 200,000 characters and 1 MB.'}</small>
    <div className="n-ws__composerrow">
      <button type="button" className="n-btn" disabled={busy || checking || saving || !transcript.trim()} onClick={() => void preview()}>
        {checking ? (ro ? 'Analizez…' : 'Previewing…') : (ro ? 'Previzualizează' : 'Preview suggestions')}
      </button>
      <button type="button" className="n-btn" disabled={busy || checking || saving || (!transcript && !items.length)} onClick={() => changeTranscript('')}>
        {ro ? 'Renunță' : 'Discard'}
      </button>
    </div>
    {needsAck && <div role="alert">
      {warnings.truncated && <p>{ro ? 'Previzualizarea este incompletă. Verifică textul original.' : 'Preview is incomplete. Check the original text.'}</p>}
      {warnings.suspicious && <p>{ro ? 'Textul poate conține instrucțiuni nesigure. Verifică fiecare sugestie.' : 'Text may contain unsafe instructions. Review every suggestion.'}</p>}
      <label><input type="checkbox" checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)} />
        {ro ? 'Am verificat avertismentele' : 'I reviewed the warnings'}</label>
    </div>}
    {items.map(item => <fieldset key={item.key} className="n-ws__composer" disabled={busy || saving}>
      <legend>{item.kind === 'decision' ? (ro ? 'Decizie' : 'Decision') : (ro ? 'Acțiune' : 'Action')}
        {item.line > 0 ? ` · ${ro ? 'Linia' : 'Line'} ${item.line}` : ` · ${ro ? 'Manual' : 'Manual'}`}</legend>
      <label><input type="checkbox" checked={item.selected} onChange={event => update(item.key, { selected: event.target.checked })} />
        {ro ? 'Include' : 'Include'}</label>
      <label>{ro ? 'Formulare' : 'Wording'}
        <textarea className="n-field" rows={2} value={item.text}
          onChange={event => update(item.key, { text: event.target.value })} />
      </label>
      <label>{ro ? 'Responsabil' : 'Owner'}
        <input className="n-field" value={item.assignee}
          onChange={event => update(item.key, { assignee: event.target.value })} />
      </label>
      {item.quote && <blockquote>{item.quote}</blockquote>}
    </fieldset>)}
    <div className="n-ws__composerrow">
      <button type="button" className="n-btn" disabled={busy || saving} onClick={() => add('decision')}>{ro ? 'Adaugă decizie' : 'Add decision'}</button>
      <button type="button" className="n-btn" disabled={busy || saving} onClick={() => add('action')}>{ro ? 'Adaugă acțiune' : 'Add action'}</button>
    </div>
    <label>{ro ? 'Titlul cardului' : 'Card title'}
      <input className="n-field" value={title} onChange={event => setTitle(event.target.value)} disabled={busy || saving} />
    </label>
    <small>{ro ? 'Titlu' : 'Title'} {titleLength} / 140 · {ro ? 'Conținut' : 'Content'} {contentLength} / 64,000</small>
    {missingText && <p role="status">{ro ? 'Completează sau debifează rândurile goale.' : 'Fill in or uncheck the empty items.'}</p>}
    {content && <><strong>{ro ? 'Conținutul cardului' : 'Selected Markdown preview'}</strong>
      <pre className="n-ws-pre" tabIndex={0}>{content}</pre></>}
    <button type="button" className="n-btn n-btn--primary" disabled={!canSave} onClick={() => void saveReview()}>
      {ro ? `Salvează pe ${board.title}` : `Save to ${board.title}`}
    </button>
    {message && <p role="status">{message}</p>}
    </div>
  </details>;
}
