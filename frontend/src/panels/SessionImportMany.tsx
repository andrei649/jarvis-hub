/* H141 — import several portable chats at once: many .json files, or a .jsonl file with one
   portable chat per line. Each chat is previewed by the hub, the owner ticks the ones to
   keep, and one confirmation imports those, each bound to the hash of its own preview.
   An import can be undone while the chat is as it was imported: the undo names the
   revision the import answered with, so a chat used since is never deleted by it. Every undo
   from one open panel carries the same request id: together they are one deleted set, so
   undoing many imports does not push real deletes out of "recently deleted". */
import React, { useEffect, useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { whyLeft } from './SessionPrune';

const MAX_CHAT_BYTES = 2 * 1024 * 1024;
const MAX_FILE_BYTES = 32 * 1024 * 1024;
export const MAX_IMPORT_CHATS = 100;
type Item = { key: string; from: string; raw: string; sha: string; title: string; turns: number; existing: boolean;
  archived: boolean; error: string; ticked: boolean; done?: { session_id: string; revision?: string; existing: boolean }; undo?: string; undone?: boolean };

/** The chats in a file: one JSON document, or one per line of a .jsonl file. */
export function portableChats(name: string, text: string): string[] {
  return /\.jsonl$/i.test(name) ? text.split(/\r?\n/).filter((line) => line.trim()) : [text];
}
function portable(raw: string): boolean {
  try {
    const value = JSON.parse(raw);
    return typeof value?.session_id === 'string' && Array.isArray(value.turns) && 'schema_version' in value;
  } catch { return false; }
}
const refused = (error: any) => error?.status === 401 || error?.status === 403 ? 'owner authorization required'
  : error?.status === 409 ? 'it changed after the preview' : 'the hub did not accept this chat';

/** Delete the copy an import made, if it is still as it was imported; what to tell the owner. */
export async function undoImport(chat: { session_id: string; revision?: string }, request: string): Promise<{ undone: boolean; text: string }> {
  try {
    const answer: any = await apiPost('/sessions/prune', { confirm: 'DELETE', request_id: request,
      chats: [{ session_id: chat.session_id, revision: chat.revision }] }, { admin: true, accept: (status) => status === 409 });
    if (answer?.ok) return { undone: true, text: 'import undone' };
    if (answer?.reason === 'changed') return { undone: false, text: 'kept: this chat was used or changed since the import' };
    const row = answer?.failed?.[0];
    return { undone: false, text: row?.sessions ? `the chat is deleted, but ${whyLeft(row)}; undo again to finish`
      : `not undone${row ? `: ${whyLeft(row)}` : ''}` };
  } catch (error: any) {
    return { undone: false, text: error?.status ? 'not undone: the hub refused'
      : 'the hub did not answer, so it may be undone already; try again to make sure' };
  }
}

export function SessionImportMany({ files, undoRequest, onImported, onClose }: {
  files: File[]; undoRequest: string; onImported: (result: any) => void; onClose: () => void }) {
  const [items, setItems] = useState<Item[]>([]);
  const [stage, setStage] = useState<'checking' | 'ready' | 'importing' | 'done'>('checking');
  const [note, setNote] = useState('');
  const alive = useRef(0);
  const undoing = useRef(new Set<string>());
  const patch = (key: string, change: Partial<Item>) =>
    setItems((previous) => previous.map((item) => item.key === key ? { ...item, ...change } : item));

  useEffect(() => {
    const turn = ++alive.current;
    const current = () => alive.current === turn;
    const read = async () => {
      setItems([]); setStage('checking'); setNote('');
      let count = 0; let dropped = 0;
      for (const [n, file] of files.entries()) {
        const blank = { key: `${n}`, from: file.name || `file ${n + 1}`, raw: '', sha: '', title: '', turns: 0,
          existing: false, archived: false, ticked: false };
        let chats: string[];
        try {
          if (!file.size || file.size > MAX_FILE_BYTES) throw new Error('size');
          chats = portableChats(file.name || '', new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()));
        } catch {
          if (!current()) return;
          setItems((previous) => [...previous, { ...blank, error: 'not a readable UTF-8 file of at most 32 MiB' }]);
          continue;
        }
        for (const [line, raw] of chats.entries()) {
          if (count >= MAX_IMPORT_CHATS) { dropped += chats.length - line; break; }
          ++count;
          const item: Item = { ...blank, raw, key: `${n}:${line}`, error: '',
            from: chats.length > 1 ? `${blank.from} line ${line + 1}` : blank.from };
          // Checked here first: text that is no portable chat never leaves the browser.
          if (new Blob([raw]).size > MAX_CHAT_BYTES) item.error = 'larger than 2 MiB';
          else if (!portable(raw)) item.error = 'not a portable Nerva chat';
          else {
            try {
              const answer: any = await apiPost('/sessions/import', { transcript: raw }, { admin: true });
              if (!/^[a-f0-9]{64}$/.test(answer?.preview_sha256)) throw new Error('invalid preview');
              Object.assign(item, { sha: answer.preview_sha256, title: answer.title || '', turns: answer.turn_count,
                existing: !!answer.existing, archived: !!answer.archived, ticked: !answer.existing });
            } catch (error) { item.error = refused(error); }
          }
          if (!current()) return;
          setItems((previous) => [...previous, item]);
        }
      }
      if (dropped) setNote(`Only the first ${MAX_IMPORT_CHATS} chats are listed; ${dropped} are left out.`);
      setStage('ready');
    };
    void read();
    return () => { ++alive.current; };
  }, [files]);

  const chosen = items.filter((item) => item.ticked && item.sha && !item.done);
  const confirm = async () => {
    if (stage !== 'ready' || !chosen.length) return;
    const turn = alive.current;
    setStage('importing');
    let last: any = null;
    for (const item of chosen) {
      try {
        const answer: any = await apiPost('/sessions/import', { transcript: item.raw, confirm_sha256: item.sha }, { admin: true });
        if (typeof answer?.session_id !== 'string') throw new Error('invalid import');
        last = answer;
        if (alive.current === turn) patch(item.key, { title: answer.title || '',
          done: { session_id: answer.session_id, revision: answer.revision, existing: !!answer.existing } });
      } catch (error) {
        if (alive.current === turn) patch(item.key, { error: refused(error), ticked: false });
      }
      if (alive.current !== turn) return;
    }
    setStage('done');
    if (last) onImported(last);
  };
  const undo = async (item: Item) => {
    if (!item.done?.revision || undoing.current.has(item.key)) return;
    undoing.current.add(item.key);
    patch(item.key, { undo: 'undoing…' });
    const { undone, text } = await undoImport(item.done, undoRequest);
    undoing.current.delete(item.key);
    patch(item.key, { undo: text, undone });
    if (undone) onImported({ archived: item.archived });
  };
  return <div role="group" aria-label="Import several chats" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
    {stage === 'checking' && <div role="status">Checking portable chats…</div>}
    {stage === 'importing' && <div role="status">Importing…</div>}
    {items.map((item) => <div key={item.key} style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', padding: '2px 0' }}>
      <label><input type="checkbox" aria-label={`import ${item.title || item.from}`} checked={item.ticked}
        disabled={stage !== 'ready' || !item.sha || !!item.done} onChange={(event) => patch(item.key, { ticked: event.target.checked })} />
        {' '}{item.title || 'Untitled'} · {item.from}{item.sha && ` · ${item.turns} turns · goes to ${item.archived ? 'archived' : 'chats'}`}
        {item.existing && !item.done && ' · already imported'}</label>
      {item.error && <span role="alert" style={{ color: 'var(--red)' }}>{item.error}</span>}
      {item.done && <span>{item.done.existing ? 'was already here' : 'imported'}</span>}
      {item.done && !item.done.existing && item.done.revision && !item.undone &&
        <button className="tool-btn" aria-label={`undo import of ${item.title || item.from}`} onClick={() => void undo(item)}>undo import</button>}
      {item.undo && <span role="status">{item.undo}</span>}
    </div>)}
    {note && <div role="status">{note}</div>}
    <div style={{ color: 'var(--ink-2)', marginTop: 4 }}>Imported turns are owner-only text, without the original tools or files.</div>
    <div style={{ display: 'flex', gap: 6, marginTop: 5 }}>
      {stage !== 'done' && <button className="tool-btn" disabled={stage !== 'ready' || !chosen.length} onClick={() => void confirm()}>
        import selected ({chosen.length})</button>}
      <button className="tool-btn" disabled={stage === 'importing'} onClick={onClose}>{stage === 'done' ? 'close' : 'cancel import'}</button>
    </div>
  </div>;
}
