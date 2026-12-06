import React, { useEffect, useRef, useState } from 'react';
import { apiEditOffice, apiPostOfficePreview } from '../api/client';

type Kind = 'docx' | 'xlsx' | 'pptx';
type Segment = { label: string; text: string; truncated: boolean };
type Preview = { kind: Kind; segments: Segment[]; total_segments: number };
type BoardFiles = { original: File; current: File; edited: boolean;
  lastEdit?: { kind: Kind; target: string; replacement: string; sheet?: string } };

const MAX_FILE = 8 * 1024 * 1024;
const DB_NAME = 'nerva-workshop-office';
const STORE = 'board-files';
const FORMULA = /^=\s*(SUM|AVERAGE|MIN|MAX|COUNT|COUNTA|ROUND)\([A-Z]{1,3}[1-9][0-9]{0,5}(?::[A-Z]{1,3}[1-9][0-9]{0,5})?(?:\s*,\s*(?:[A-Z]{1,3}[1-9][0-9]{0,5}(?::[A-Z]{1,3}[1-9][0-9]{0,5})?|-?[0-9]{1,2}))*\)\s*$/i;

function kindOf(file: File): Kind | null {
  const match = /\.(docx|xlsx|pptx)$/i.exec(file.name);
  return match ? match[1].toLowerCase() as Kind : null;
}

function previewOf(value: unknown, kind: Kind): Preview {
  if (!value || typeof value !== 'object') throw new Error('Invalid Office preview');
  const data = value as Preview;
  if (data.kind !== kind || !Array.isArray(data.segments) || !data.segments.length || data.segments.length > 32 ||
      !Number.isInteger(data.total_segments) || data.total_segments < data.segments.length ||
      data.segments.some(segment => !segment || typeof segment.label !== 'string' || !segment.label ||
        segment.label.length > 200 || typeof segment.text !== 'string' || segment.text.length > 12000 ||
        typeof segment.truncated !== 'boolean')) throw new Error('Invalid Office preview');
  return data;
}

async function officeStore<T>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest): Promise<T> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction(STORE, mode);
      const request = action(tx.objectStore(STORE));
      tx.oncomplete = () => resolve(request.result as T);
      tx.onabort = () => reject(tx.error || new Error('Browser storage unavailable'));
      tx.onerror = () => reject(tx.error || new Error('Browser storage unavailable'));
    });
  } finally { db.close(); }
}

export function removeBoardOfficeFile(boardId: string): Promise<void> {
  return officeStore<void>('readwrite', store => store.delete(boardId));
}

function download(file: File, name: string): void {
  const url = URL.createObjectURL(file);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function refusal(error: unknown, ro: boolean): string {
  const reason = (error as { body?: { reason?: string } })?.body?.reason;
  if (reason === 'unsupported_formula') {
    return ro ? 'Această formulă nu face parte din gramatica sigură de formule.' : 'This formula is outside the safe formula grammar.';
  }
  if (reason === 'unsupported_office_feature') {
    return ro ? 'Acest fișier conține o componentă sau structură Office neacceptată. Originalul rămâne neschimbat.' : 'This file contains an unsupported Office part or structure. The original is unchanged.';
  }
  if (reason === 'invalid_office_target') {
    return ro ? 'Alege un text de paragraf unic, o singură celulă editabilă sau un text din slide-ul selectat.' : 'Choose unique paragraph text, a single editable cell, or text on the selected slide.';
  }
  return ro ? 'Fișierul Office nu a putut fi examinat. Originalul rămâne neschimbat.' : 'The Office file could not be reviewed. The original is unchanged.';
}

export function OfficeFileEditor({ boardId, lang }: { boardId: string; lang: string }) {
  const ro = lang === 'ro';
  const [files, setFiles] = useState<BoardFiles | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [segment, setSegment] = useState(0);
  const [target, setTarget] = useState('');
  const [replacement, setReplacement] = useState('');
  const [formulaMode, setFormulaMode] = useState(false);
  const [candidate, setCandidate] = useState<{ file: File; preview: Preview;
    edit: { kind: Kind; target: string; replacement: string; sheet?: string } } | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const abort = useRef<AbortController | null>(null);
  const generation = useRef(0);

  async function inspect(file: File, signal: AbortSignal): Promise<Preview> {
    const kind = kindOf(file);
    if (!kind || !file.size || file.size > MAX_FILE) {
      throw new Error(ro ? 'Alege un fișier DOCX, XLSX sau PPTX de cel mult 8 MiB.' : 'Choose a DOCX, XLSX, or PPTX file up to 8 MiB.');
    }
    const response = await apiPostOfficePreview(file, kind, signal);
    if (!response.ok) {
      throw new Error(ro ? 'Acest fișier Office nu poate fi previzualizat în siguranță.' : 'This Office file cannot be previewed safely.');
    }
    return previewOf(await response.json(), kind);
  }

  useEffect(() => {
    const current = ++generation.current;
    const controller = new AbortController();
    abort.current = controller;
    setFiles(null); setPreview(null); setCandidate(null); setMessage(''); setSegment(0);
    void officeStore<BoardFiles | undefined>('readonly', store => store.get(boardId)).then(async saved => {
      if (!saved || controller.signal.aborted || current !== generation.current) return;
      const reviewed = await inspect(saved.current, controller.signal);
      if (controller.signal.aborted || current !== generation.current) return;
      setFiles(saved); setPreview(reviewed);
    }).catch(() => {
      if (!controller.signal.aborted && current === generation.current)
        setMessage(ro ? 'Fișierul Office local salvat nu a putut fi redeschis. Alege-l din nou.' : 'Saved local Office file could not be reopened. Choose it again.');
    });
    return () => { controller.abort(); ++generation.current; };
  }, [boardId]);

  async function choose(file: File | undefined) {
    if (!file) return;
    const current = ++generation.current;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setBusy(true); setMessage(''); setCandidate(null);
    try {
      const reviewed = await inspect(file, controller.signal);
      if (controller.signal.aborted || current !== generation.current) return;
      const next = { original: file, current: file, edited: false };
      if (controller.signal.aborted || current !== generation.current) return;
      setFiles(next); setPreview(reviewed); setSegment(0); setTarget(''); setReplacement(''); setFormulaMode(false);
      try { await officeStore<void>('readwrite', store => store.put(next, boardId)); }
      catch { setMessage(ro ? 'Stocarea în browser este indisponibilă. Descarcă fișierul; va trebui ales din nou după reîncărcare.' : 'Browser storage is unavailable. Download your file; it will need to be chosen again after reload.'); }
    } catch (error) {
      if (!controller.signal.aborted && current === generation.current)
        setMessage(error instanceof Error ? error.message : (ro ? 'Fișier Office indisponibil.' : 'Office file unavailable.'));
    } finally { if (current === generation.current) setBusy(false); }
  }

  async function review() {
    if (!files || !preview || busy) return;
    const kind = preview.kind;
    const sheet = kind === 'docx' ? undefined : preview.segments[segment]?.label;
    const selectedTarget = kind === 'xlsx' ? target.trim().toUpperCase() : target;
    if (!selectedTarget || selectedTarget.length > 2048 || replacement.length > 8192 ||
        (kind !== 'xlsx' && !preview.segments[segment]?.text.includes(target)) ||
        (kind === 'xlsx' && (!/^[A-Z]{1,3}[1-9][0-9]{0,6}$/.test(selectedTarget) || !sheet ||
          (formulaMode && !FORMULA.test(replacement))))) {
      setMessage(ro
        ? 'Verifică mai întâi o țintă și o înlocuire valide. Formulele sigure folosesc SUM, AVERAGE, MIN, MAX, COUNT, COUNTA sau ROUND cu referințe de celule.'
        : 'Review a valid target and replacement first. Safe formulas use SUM, AVERAGE, MIN, MAX, COUNT, COUNTA, or ROUND with cell references.');
      return;
    }
    const current = ++generation.current;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setBusy(true); setMessage(''); setCandidate(null);
    try {
      const bytes = new Uint8Array(await files.current.arrayBuffer());
      if (bytes.length !== files.current.size || bytes.length > MAX_FILE) throw new Error('File exceeds the edit limit.');
      const chunks: string[] = [];
      for (let at = 0; at < bytes.length; at += 32768)
        chunks.push(String.fromCharCode(...bytes.subarray(at, at + 32768)));
      const blob = await apiEditOffice({ kind, source_base64: btoa(chunks.join('')), target: selectedTarget, replacement,
        ...(sheet ? { sheet } : {}), ...(formulaMode ? { formula_mode: true } : {}) }, controller.signal);
      if (!blob.size || blob.size > MAX_FILE) throw new Error('Edited copy exceeds the reopen limit.');
      const candidateFile = new File([blob], files.current.name, { type: blob.type });
      const after = await inspect(candidateFile, controller.signal);
      if (controller.signal.aborted || current !== generation.current) return;
      setCandidate({ file: candidateFile, preview: after,
        edit: { kind, target: selectedTarget, replacement, ...(sheet ? { sheet } : {}) } });
    } catch (error) {
      if (!controller.signal.aborted && current === generation.current) setMessage(refusal(error, ro));
    } finally { if (current === generation.current) setBusy(false); }
  }

  async function apply() {
    if (!files || !candidate || busy) return;
    setBusy(true); setMessage('');
    const next = { original: files.original, current: candidate.file, edited: true, lastEdit: candidate.edit };
    try {
      await officeStore<void>('readwrite', store => store.put(next, boardId));
      setFiles(next); setPreview(candidate.preview); setCandidate(null); setTarget(''); setReplacement('');
      setMessage(ro ? 'Copia editată este gata. Descarcă pentru o copie portabilă.' : 'Edited copy is ready. Download it for a portable copy.');
    } catch { setMessage(ro ? 'Stocarea în browser a eșuat. Originalul rămâne neschimbat; reexaminează sau descarcă acum copia examinată.' : 'Browser storage failed. The original is unchanged; review again or download the candidate now.'); }
    finally { setBusy(false); }
  }

  async function remove() {
    if (busy) return;
    abort.current?.abort(); ++generation.current;
    setBusy(true);
    try {
      await removeBoardOfficeFile(boardId);
      setFiles(null); setPreview(null); setCandidate(null); setMessage('');
    } catch { setMessage(ro ? 'Copia Office locală nu a putut fi eliminată din acest browser.' : 'The local Office copy could not be removed from this browser.'); }
    finally { setBusy(false); }
  }

  return <section className="n-ws-office-editor" aria-label={ro ? 'Fișier Office pentru tablă' : 'Board Office file'}>
    <h3>{ro ? 'Editare Office nativă' : 'Native Office editing'}</h3>
    <p>{ro ? 'Fișierul rămâne în acest browser, asociat cu tabla. Previzualizarea și editarea sunt trimise doar către hubul conectat.' :
      'The file stays in this browser, linked to this board. Preview and edit send it only to the connected hub.'}</p>
    <label>{ro ? 'Alege DOCX, XLSX sau PPTX (maxim 8 MiB)' : 'Choose DOCX, XLSX, or PPTX (8 MiB max)'}
      <input type="file" accept=".docx,.xlsx,.pptx" disabled={busy} onChange={event => {
        void choose(event.target.files?.[0]); event.target.value = '';
      }} />
    </label>
    {files && preview && <>
      <p>{files.current.name} · {preview.kind.toUpperCase()} · {preview.total_segments} {ro ? 'secțiuni' : 'sections'}</p>
      <button type="button" disabled={busy} onClick={() => download(files.original, files.original.name)}>{ro ? 'Descarcă originalul' : 'Download original'}</button>{' '}
      {files.edited && <button type="button" disabled={busy} onClick={() => download(files.current, files.current.name.replace(/\.(docx|xlsx|pptx)$/i, ' edited.$1'))}>{ro ? 'Descarcă copia editată' : 'Download edited copy'}</button>}{' '}
      <button type="button" disabled={busy} onClick={() => void remove()}>{ro ? 'Elimină fișierul local' : 'Remove local file'}</button>
      <label>{preview.kind === 'xlsx' ? (ro ? 'Foaie' : 'Sheet') : preview.kind === 'pptx' ? (ro ? 'Slide' : 'Slide') : (ro ? 'Document' : 'Document')}
        <select value={segment} disabled={busy} onChange={event => { setSegment(Number(event.target.value)); setCandidate(null); }}>
          {preview.segments.map((part, index) => <option key={index} value={index}>{part.label}</option>)}
        </select>
      </label>
      <pre aria-label={ro ? 'Previzualizare originală' : 'Current preview'}>{preview.segments[segment]?.text}</pre>
      {files.lastEdit && <p>{ro ? 'Ultima editare aplicată' : 'Last applied edit'}: {files.lastEdit.sheet ? `${files.lastEdit.sheet} · ` : ''}
        {files.lastEdit.target} → {files.lastEdit.replacement}</p>}
      {/* shortcut: XLSX preview does not calculate formulas, upgrade when a trusted local evaluator exists. */}
      {files.lastEdit?.kind === 'xlsx' && files.lastEdit.replacement.startsWith('=') &&
        <p>{ro ? 'Rezultatul formulei apare după recalcularea fișierului într-o aplicație de calcul tabelar.' :
          'The formula result appears after a spreadsheet app recalculates the file.'}</p>}
      {preview.segments[segment]?.truncated && <p>{ro ? 'Previzualizare trunchiată; alege un fragment vizibil.' : 'Preview truncated; choose visible text.'}</p>}
      <label>{preview.kind === 'xlsx' ? (ro ? 'Celulă (A1)' : 'Cell (A1)') : (ro ? 'Text exact de înlocuit' : 'Exact text to replace')}
        <input value={target} maxLength={2048} disabled={busy} onChange={event => { setTarget(event.target.value); setCandidate(null); }} />
      </label>
      {preview.kind === 'xlsx' && <label><input type="checkbox" checked={formulaMode} disabled={busy} onChange={event => { setFormulaMode(event.target.checked); setCandidate(null); }} />
        {ro ? 'Formulă sigură (=SUM(A1:A5), etc.)' : 'Safe formula (=SUM(A1:A5), etc.)'}</label>}
      <label>{ro ? 'Înlocuire' : 'Replacement'}
        <textarea value={replacement} maxLength={8192} disabled={busy} onChange={event => { setReplacement(event.target.value); setCandidate(null); }} />
      </label>
      <button type="button" disabled={busy} onClick={() => void review()}>{ro ? 'Examinează editarea' : 'Review edit'}</button>
      {candidate && <div role="region" aria-label={ro ? 'Examinare înainte de aplicare' : 'Review before apply'}>
        <p>{ro ? 'Țintă' : 'Target'}: {target} → {replacement}</p>
        <pre aria-label={ro ? 'Previzualizare copie editată' : 'Edited preview'}>{candidate.preview.segments[segment]?.text || candidate.preview.segments[0]?.text}</pre>
        <button type="button" disabled={busy} onClick={() => void apply()}>{ro ? 'Aplică la copie' : 'Apply to copy'}</button>{' '}
        <button type="button" disabled={busy} onClick={() => download(candidate.file, candidate.file.name.replace(/\.(docx|xlsx|pptx)$/i, ' reviewed.$1'))}>{ro ? 'Descarcă copia examinată' : 'Download reviewed copy'}</button>
      </div>}
    </>}
    {busy && <p role="status">{ro ? 'Se procesează…' : 'Processing…'}</p>}
    {message && <p role="alert">{message}</p>}
  </section>;
}
