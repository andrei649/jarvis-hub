import React, { useEffect, useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { SessionImportMany, undoImport } from './SessionImportMany';
import { requestId } from './SessionPrune';

const MAX_FILE_BYTES = 2 * 1024 * 1024;
type ArchiveOrigin = 'manual' | 'auto_idle' | 'imported';
type ProjectStatus = 'attached' | 'absent';
type PlacementExtras = {
  archive_origin?: ArchiveOrigin | null;
  project_id?: string | null;
  requested_project_id?: string | null;
  project_status?: ProjectStatus;
};
type Preview = { preview_sha256: string; source_session_id: string; turn_count: number;
  title: string | null; archived: boolean; pinned: boolean; legacy: boolean; existing: boolean } & PlacementExtras;
type Imported = { session_id: string; turn_count: number; title: string | null;
  archived: boolean; pinned: boolean; existing: boolean; revision?: string | null } & PlacementExtras;

const VALID_ID_RE = /^[A-Za-z0-9_-]{1,128}$/;

function validOrigin(value: unknown): boolean {
  return value === undefined || value === null || value === 'manual' || value === 'auto_idle' || value === 'imported';
}
function validOptionalId(value: unknown): boolean {
  return value === undefined || value === null || (typeof value === 'string' && VALID_ID_RE.test(value));
}
function validSummary(value: any): boolean {
  return value && typeof value === 'object' && !Array.isArray(value)
    && Number.isSafeInteger(value.turn_count) && value.turn_count >= 0
    && (value.title === null || (typeof value.title === 'string' && Array.from(value.title).length <= 100))
    && typeof value.archived === 'boolean' && typeof value.pinned === 'boolean'
    && validOrigin(value.archive_origin)
    && validOptionalId(value.project_id)
    && validOptionalId(value.requested_project_id)
    && (value.project_status === undefined || value.project_status === 'attached' || value.project_status === 'absent');
}
function originLabel(origin?: ArchiveOrigin | null): string {
  if (origin === 'auto_idle') return 'auto-idle';
  if (origin === 'manual' || origin === 'imported') return origin;
  return '';
}
function validPreview(value: any): value is Preview {
  return validSummary(value) && /^[a-f0-9]{64}$/.test(value.preview_sha256)
    && typeof value.source_session_id === 'string' && VALID_ID_RE.test(value.source_session_id)
    && typeof value.legacy === 'boolean' && typeof value.existing === 'boolean';
}
function validImported(value: any): value is Imported {
  return validSummary(value) && typeof value.session_id === 'string'
    && VALID_ID_RE.test(value.session_id) && typeof value.existing === 'boolean'
    && (value.revision === undefined || value.revision === null || /^[a-f0-9]{64}$/.test(value.revision));
}
function safeError(error: any): string {
  if (error?.name === 'AbortError') return 'File selection cancelled.';
  if (error?.status === 401 || error?.status === 403) return 'Owner authorization required.';
  if (error?.status === 409) return 'The preview expired or the chat already changed. Choose the file again.';
  return 'Could not process this portable chat file. Check the file and try again.';
}

export function SessionRestore({ onImported }: { onImported: (result: Imported) => void }) {
  const [stage, setStage] = useState<'idle' | 'reading' | 'previewing' | 'ready' | 'importing' | 'done'>('idle');
  const [pending, setPending] = useState<{ raw: string; preview: Preview } | null>(null);
  const [imported, setImported] = useState<Imported | null>(null);
  const [error, setError] = useState('');
  const [many, setMany] = useState<File[] | null>(null);   // H141: several files, or a .jsonl
  const [undo, setUndo] = useState<{ busy: boolean; undone: boolean; text: string } | null>(null);
  const undoRequest = useRef('');                          // H141: one for every undo from this panel
  if (!undoRequest.current) undoRequest.current = requestId();
  const generation = useRef(0);
  const confirming = useRef(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => () => { ++generation.current; }, []);

  const clear = () => {
    ++generation.current;
    setPending(null); setImported(null); setError(''); setStage('idle'); setMany(null); setUndo(null);
    if (input.current) input.current.value = '';
  };
  const choose = async (files: File[]) => {
    if (confirming.current) return;
    if (files.length > 1 || /\.jsonl$/i.test(files[0]?.name || '')) { clear(); setMany(files); return; }
    const file = files[0];
    clear();
    if (!file) return;
    const request = ++generation.current;
    const current = () => generation.current === request;
    if (!file.size || file.size > MAX_FILE_BYTES) {
      setError('Choose a nonempty JSON file of at most 2 MiB.');
      return;
    }
    setStage('reading');
    let raw: string;
    try {
      const bytes = await file.arrayBuffer();
      if (!current()) return;
      if (!bytes.byteLength || bytes.byteLength > MAX_FILE_BYTES) throw new Error('size');
      raw = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    } catch (failure) {
      if (current()) setError(failure instanceof TypeError ? 'File must contain valid UTF-8.' : 'Could not read a valid JSON file of at most 2 MiB.');
      if (current()) setStage('idle');
      return;
    }
    if (!current()) return;
    setStage('previewing');
    try {
      const response = await apiPost('/sessions/import', { transcript: raw }, { admin: true });
      if (!current()) return;
      if (!validPreview(response)) throw new Error('invalid preview');
      setPending({ raw, preview: response });
      setStage('ready');
    } catch (failure) {
      if (current()) { setError(safeError(failure)); setStage('idle'); }
    }
  };
  const confirm = async () => {
    if (!pending || stage !== 'ready' || confirming.current) return;
    confirming.current = true;
    const request = generation.current;
    setStage('importing'); setError('');
    try {
      const response = await apiPost('/sessions/import',
        { transcript: pending.raw, confirm_sha256: pending.preview.preview_sha256 }, { admin: true });
      if (generation.current !== request) return;
      if (!validImported(response)) throw new Error('invalid import');
      setPending(null); setImported(response); setStage('done');
      onImported(response);
    } catch (failure) {
      if (generation.current === request) { setError(safeError(failure)); setPending(null); setStage('idle'); }
    } finally { confirming.current = false; }
  };
  const undoOne = async () => {
    if (!imported || undo?.busy) return;
    const request = generation.current;
    setUndo({ busy: true, undone: false, text: 'undoing…' });
    const answer = await undoImport({ session_id: imported.session_id, revision: imported.revision ?? undefined }, undoRequest.current);
    if (generation.current === request) setUndo({ busy: false, ...answer });
    if (answer.undone) onImported(imported);
  };
  return <section aria-label="Restore a portable chat" style={{ borderTop: '1px solid var(--panel-line)', paddingTop: 8, marginBottom: 8, overflowWrap: 'anywhere' }}>
    <div style={{ fontSize: 'var(--n-fs-label)', marginBottom: 4 }}>Restore portable chats</div>
    <label style={{ display: 'block', fontSize: 'var(--n-fs-meta)' }}>Choose portable chat JSON
      <input ref={input} aria-label="Choose portable chat JSON" type="file" multiple accept=".json,.jsonl,application/json"
        disabled={stage === 'importing'} onChange={(event) => void choose(Array.from(event.target.files || []))}
        style={{ display: 'block', maxWidth: '100%', marginTop: 4 }} />
    </label>
    <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
      Up to 2 MiB a chat, strict UTF-8. Choose several files, or a .jsonl file with one chat per line, to pick from them. Choosing a file sends it to this hub for preview. No chat is saved until you confirm.
    </div>
    {many && <SessionImportMany files={many} undoRequest={undoRequest.current} onImported={onImported} onClose={clear} />}
    {(stage === 'reading' || stage === 'previewing' || stage === 'importing') &&
      <div role="status">{stage === 'importing' ? 'Restoring chat…' : 'Checking portable chat…'}</div>}
    {pending && stage === 'ready' && <div style={{ marginTop: 6 }}>
      <div role="status" style={{ fontSize: 'var(--n-fs-meta)' }}>
        {pending.preview.existing ? 'Already imported' : 'Preview'} · {pending.preview.title || 'Untitled'} · {pending.preview.turn_count} turns · source {pending.preview.source_session_id}
        {' · '}will appear in {pending.preview.archived ? `archived${originLabel(pending.preview.archive_origin) ? ` (${originLabel(pending.preview.archive_origin)})` : ''}` : 'chats'}
        {' · '}{pending.preview.pinned ? 'pinned' : 'unpinned'}
        {pending.preview.project_status === 'attached' && pending.preview.project_id ? ` · project ${pending.preview.project_id} attached` : ''}
        {pending.preview.project_status === 'absent' && pending.preview.requested_project_id ? ` · project ${pending.preview.requested_project_id} absent · will restore detached` : ''}.
      </div>
      {pending.preview.legacy && !pending.preview.existing && <div style={{ fontSize: 'var(--n-fs-meta)' }}>Older exports default to archived and unpinned.</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        Restored turns are owner-only imported text. The copy includes no original tools, files, or project links. Archive is a list filter.
      </div>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>
        {pending.preview.existing ? 'Nerva will show the existing chat and leave its placement unchanged.'
          : 'The title is suggested. Nerva adds a number if it is taken.'}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 5 }}>
        <button className="tool-btn" onClick={() => void confirm()} aria-label="Confirm chat restore">confirm restore</button>
        <button className="tool-btn" onClick={clear} aria-label="Cancel chat restore">cancel</button>
      </div>
    </div>}
    {imported && stage === 'done' && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 5 }}>
      Chat {imported.session_id} {imported.existing ? 'already existed' : 'restored'} · {imported.turn_count} turns
      {' · '}{imported.title || 'Untitled'} · shown in {imported.archived ? `archived${originLabel(imported.archive_origin) ? ` (${originLabel(imported.archive_origin)})` : ''}` : 'chats'}
      {' · '}{imported.pinned ? 'pinned' : 'unpinned'}
      {imported.project_status === 'attached' && imported.project_id ? ` · project ${imported.project_id}` : ''}
      {imported.project_status === 'absent' && imported.requested_project_id ? ` · detached from missing project ${imported.requested_project_id}` : ''}.
      {!imported.existing && imported.revision && !undo?.undone && <> <button className="tool-btn" disabled={!!undo?.busy}
        aria-label={`undo import of ${imported.title || imported.session_id}`} onClick={() => void undoOne()}>undo import</button></>}
      {undo && <> {undo.text}</>}
    </div>}
    {error && <div role="alert" style={{ color: 'var(--red)', fontSize: 'var(--n-fs-meta)', marginTop: 5 }}>{error}</div>}
  </section>;
}
