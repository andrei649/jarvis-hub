/* The two questions of the Files panel (H142): where a file goes, and what happens to the one that
   already has its name. The hub finds the collision and keeps the replaced file in the trash
   (agents/core/file_browser.py); nothing is chosen for the owner here. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet } from '../api/client';
import { showDateTime } from '../clock';
import { inpS, mono, refusalReason } from '../panel-kit';
import { humanSize } from '../preview/FilePreview';

export type Root = { id: string; label: string; path: string };
export type Taken = {
  error: string; detail?: string; can_replace: boolean; free_name: string;
  existing: { path: string; kind: string; size?: number; modified: number; mark: string };
};
export type Choice = 'keep_both' | 'replace' | 'skip';

/** The hub's answer to a taken name, or null for any other refusal. */
export function takenBy(status: number, body: unknown): Taken | null {
  const told = body as Taken | null;
  return status === 409 && told && typeof told === 'object' && typeof told.existing?.mark === 'string'
    && typeof told.free_name === 'string' ? told : null;
}

export function TakenName({ name, size, taken, onChoice }: { name: string; size?: number; taken: Taken; onChoice: (choice: Choice) => void }) {
  const first = useRef<HTMLButtonElement | null>(null);
  useEffect(() => { first.current?.focus(); }, [taken]);
  const { existing } = taken;
  const what = existing.kind === 'dir' ? 'A folder' : existing.kind === 'file' ? 'A file' : 'Something';
  return (
    <div role="alertdialog" aria-labelledby="files-taken-name" aria-describedby="files-taken-facts"
      onKeyDown={(ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); onChoice('skip'); } }}
      style={{ border: '1px solid var(--amber)', borderRadius: 4, padding: 8, marginBottom: 6, fontSize: 'var(--n-fs-meta)' }}>
      <b id="files-taken-name">{what} with the name {name} is already there.</b>
      <p id="files-taken-facts" style={{ margin: '4px 0' }}>
        There now: <span style={mono}>{existing.path}</span>{existing.size != null ? ` · ${humanSize(existing.size)}` : ''} · changed {showDateTime(existing.modified * 1000)}.
        {size != null ? ` New: ${humanSize(size)}.` : ''}
        {taken.can_replace ? ' If you replace it, the one that is there goes to the trash of the computer Nerva runs on.'
          : taken.error === 'no_trash' && taken.detail ? ` It is not replaced: ${taken.detail}.` : ' It cannot be replaced here.'}
      </p>
      <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <button ref={first} className="tool-btn" onClick={() => onChoice('keep_both')}>keep both · as {taken.free_name}</button>
        {taken.can_replace && <button className="tool-btn" onClick={() => onChoice('replace')}>replace it</button>}
        <button className="tool-btn" onClick={() => onChoice('skip')}>do nothing</button>
      </span>
    </div>
  );
}

/** Pick one of the approved folders, or a folder inside one. */
export function MoveChooser({ name, roots, from, onPick, onClose }: {
  name: string; roots: Root[]; from: { root: string; path: string };
  onPick: (root: string, path: string) => void; onClose: () => void;
}) {
  const [root, setRoot] = useState(from.root);
  const [path, setPath] = useState(from.path);
  const [folders, setFolders] = useState<string[] | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    let live = true;
    setFolders(null); setErr('');
    apiGet<{ entries: { name: string; kind: string }[] }>(`/api/files/list?${new URLSearchParams({ root, path })}`, { admin: true })
      .then((d) => { if (live) setFolders(d.entries.filter((e) => e.kind === 'dir' && !(root === from.root && (path ? `${path}/${e.name}` : e.name) === (from.path ? `${from.path}/${name}` : name))).map((e) => e.name)); })
      .catch((e: any) => { if (live) setErr(refusalReason(e, String(e?.status || 'error'))); });
    return () => { live = false; };
  }, [root, path]);  // eslint-disable-line react-hooks/exhaustive-deps
  const label = roots.find((r) => r.id === root)?.label || '';
  const here = root === from.root && path === from.path;
  return (
    <div role="group" aria-label={`move ${name}`} style={{ border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, marginBottom: 6, fontSize: 'var(--n-fs-meta)' }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <label htmlFor="files-move-root">Move {name} to</label>
        <select id="files-move-root" value={root} onChange={(ev) => { setRoot(ev.target.value); setPath(''); }} style={inpS}>
          {roots.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
        </select>
        <span style={mono}>{path ? `/ ${path.split('/').join(' / ')}` : ''}</span>
        {path && <button className="tool-btn" aria-label="up, in the folder to move to" onClick={() => setPath(path.split('/').slice(0, -1).join('/'))}>.. up</button>}
      </div>
      {err && <p role="status" style={{ color: 'var(--amber)', margin: '4px 0' }}>refused · {err}</p>}
      {folders && (
        <ul aria-label="folders to move to" style={{ listStyle: 'none', margin: '4px 0', padding: 0, display: 'flex', gap: 4, flexWrap: 'wrap', maxHeight: 160, overflow: 'auto' }}>
          {folders.map((f) => <li key={f}><button className="tool-btn" onClick={() => setPath(path ? `${path}/${f}` : f)}>▸ {f}</button></li>)}
          {!folders.length && <li style={{ color: 'var(--ink-2)' }}>no folder in here</li>}
        </ul>
      )}
      <span style={{ display: 'flex', gap: 6 }}>
        <button className="tool-btn" disabled={here || !!err} onClick={() => onPick(root, path)}>ask to move it to {label}{path ? `/${path}` : ''}</button>
        <button className="tool-btn" onClick={onClose}>cancel</button>
      </span>
      {here && <span style={{ color: 'var(--ink-2)' }}> It is in this folder now.</span>}
    </div>
  );
}
