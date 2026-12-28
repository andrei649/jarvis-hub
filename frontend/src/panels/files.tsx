/* Files — the owner's file browser over the folders Nerva may show (G21 · H142).

   The hub decides everything that matters (agents/core/file_browser.py): which folders are
   approved, which names are never shown (credentials, keys, data stores, hidden files),
   that no link is followed and no hard link is read, and the size limits. This panel only
   shows what it is given and says why something was refused.

   - Browse a folder, look at a text, a picture, a sound or a video, download a file.
   - Upload a new file or make a folder. A name that is taken is shown with the file that has it:
     the owner keeps both, or replaces exactly that file, which goes to the trash.
   - Download asks where to save, in the system's own dialog where the browser has one. A picture or a
     file from the clipboard can be pasted on the list.
   - Show in folder is offered only in a browser on the computer Nerva runs on.
   - Rename, move, trash and delete are never done here. They become a card in the decision inbox, and
     happen only when the owner accepts it there, after the hub checks that the file is
     still the one on the card. */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiGet, apiGetFile, apiPost, apiPutBytes } from '../api/client';
import { refreshDecisions } from '../api/decisions';
import { navigatePage } from '../hud-routing';
import { pastedFiles, saveAs } from '../native-files';
import { Card, Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { FilePreview, humanSize, type FileTarget } from '../preview/FilePreview';
import { remember } from '../preview/remembered';
import { MoveChooser, TakenName, takenBy, type Choice, type Root, type Taken } from './files-move';

export { humanSize };

export const FILES_ROOTS_PATH = '/api/files/roots';

type Entry = { name: string; kind: 'dir' | 'file' | 'link' | 'other'; size?: number; modified: number; hard_link?: boolean };
type Listing = { path: string; entries: Entry[]; hidden: number; truncated: boolean; max_bytes: number };

const q = (o: Record<string, string>) => new URLSearchParams(o).toString();

const why = (err: any) => {
  const body = err?.body;
  if (body && typeof body === 'object' && typeof body.detail === 'string') return body.detail;
  return refusalReason(err, String(err?.status || 'error'));
};

export function FilesPanel() {
  const roots = useApi(FILES_ROOTS_PATH, true, true);
  const list: Root[] = Array.isArray((roots.d as any)?.roots) ? (roots.d as any).roots : [];
  const [root, setRoot] = useState('');
  const [path, setPath] = useState('');
  const [listing, setListing] = useState<Listing | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [preview, setPreview] = useState<FileTarget | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [newName, setNewName] = useState('');
  const [folder, setFolder] = useState('');
  const [moving, setMoving] = useState<Entry | null>(null);
  const [asked, setAsked] = useState<{ name: string; size?: number; taken: Taken; answer: (choice: Choice) => void } | null>(null);
  const questions = useRef<Promise<unknown>>(Promise.resolve());
  const shown = useRef({ root, path });
  shown.current = { root, path };
  const fileInput = useRef<HTMLInputElement | null>(null);

  useEffect(() => { if (!root && list.length) setRoot(list[0].id); }, [list, root]);

  const load = (r = root, p = path) => {
    if (!r) return;
    setErr(null);
    apiGet<Listing>(`/api/files/list?${q({ root: r, path: p })}`, { admin: true })
      .then((d) => { setListing(d); setPath(p); setMoving(null); })
      .catch((e: any) => setErr(why(e)));
  };
  useEffect(() => { if (root) { setPreview(null); load(root, ''); } }, [root]);  // eslint-disable-line react-hooks/exhaustive-deps

  const join = (name: string) => (path ? `${path}/${name}` : name);
  const crumbs = useMemo(() => (path ? path.split('/') : []), [path]);
  const current = list.find((r) => r.id === root);

  const open = (e: Entry) => {
    setNote(null);
    if (e.kind === 'dir') { setPreview(null); load(root, join(e.name)); return; }
    if (e.kind !== 'file') { setNote('links are never followed'); return; }
    const target = { root, path: join(e.name), label: current?.label || '' };
    apiGet(`/api/files/read?${q({ root, path: target.path })}`, { admin: true })
      .then(() => setPreview(target)).catch((x: any) => setNote(`not shown · ${why(x)}`));
  };
  const download = (e: Entry) => {
    saveAs(e.name, () => apiGetFile(`/api/files/download?${q({ root, path: join(e.name) })}`, { admin: true }))
      .then((done) => { if (done === 'saved') setNote(`saved ${e.name}`); })
      .catch((x: any) => setNote(`not downloaded · ${why(x)}`));
  };
  // The owner answers in the page; the upload or the move waits for it. A second question waits for the first.
  const choose = (name: string, taken: Taken, size?: number) => {
    const answered = questions.current.then(() => new Promise<Choice>((resolve) => {
      setNote(null);
      setAsked({ name, size, taken, answer: (choice) => { setAsked(null); resolve(choice); } });
    }));
    questions.current = answered;
    return answered;
  };
  // One file after another (a drop can carry several); each says how it went.
  const upload = async (files: FileList | File[] | null) => {
    const list = files ? Array.from(files) : [];
    const said: string[] = [];
    for (const file of list) {
      try {
        let more: Record<string, string> = {};
        for (;;) {
          setNote(`uploading ${file.name}…`);
          const r = await apiPutBytes<any>(`/api/files/upload?${q({ root, path, name: file.name, ...more })}`, file,
            { admin: true, accept: (status, body) => !!takenBy(status, body) });
          const taken = takenBy(409, r);
          if (!taken) {
            said.push(`uploaded ${r.path} · ${humanSize(r.size)}${r.replaced_kept_in ? ` · the one it replaced is in the trash (${r.replaced_kept_in})` : ''}`);
            break;
          }
          const choice = await choose(file.name, taken, file.size);
          if (choice === 'skip') { said.push(`${file.name} not uploaded · the one that is there stays`); break; }
          more = choice === 'replace' ? { replace: taken.existing.mark } : { keep_both: 'true' };
        }
      } catch (x: any) {
        said.push(`${file.name} not uploaded · ${why(x)}`);
      }
    }
    if (fileInput.current) fileInput.current.value = '';
    if (said.length) setNote(said.join(' · '));
    // The owner may look at another folder by now: that one stays.
    if (said.length && shown.current.root === root && shown.current.path === path) load();
  };
  const [dragging, setDragging] = useState(false);
  const mkdir = () => {
    const name = folder.trim();
    if (!name) return;
    apiPost('/api/files/mkdir', { root, path, name }, { admin: true })
      .then(() => { setFolder(''); setNote(`folder ${name} made`); load(); })
      .catch((x: any) => setNote(`not made · ${why(x)}`));
  };
  const queued = (r: any, what: string) => {
    setNote(`${what} waits for your decision · card #${r?.pending}${r?.existing ? ' (already waiting)' : ''} in the decision inbox`);
    void refreshDecisions(); // the docket shows the card now, not at its next poll
  };
  const trash = (e: Entry) => {
    apiPost('/api/files/trash', { root, path: join(e.name) }, { admin: true })
      .then((r) => queued(r, `${e.name} to the trash`))
      .catch((x: any) => setNote(`not asked · ${why(x)}`));
  };
  const reveal = (e: Entry) => {
    apiPost('/api/files/reveal', { root, path: join(e.name) }, { admin: true })
      .then(() => setNote(`${e.name} is shown in the file manager`))
      .catch((x: any) => setNote(`not shown in its folder · ${why(x)}`));
  };
  const remove = (e: Entry) => {
    apiPost('/api/files/delete', { root, path: join(e.name) }, { admin: true })
      .then((r) => queued(r, `delete ${e.name}`))
      .catch((x: any) => setNote(`not asked · ${why(x)}`));
  };
  const rename = (e: Entry) => {
    const to = newName.trim();
    if (!to) return;
    apiPost('/api/files/rename', { root, path: join(e.name), new_name: to }, { admin: true })
      .then((r) => { setRenaming(null); setNewName(''); queued(r, `rename ${e.name} → ${to}`); })
      .catch((x: any) => setNote(`not asked · ${why(x)}`));
  };

  const move = async (e: Entry, toRoot: string, toPath: string) => {
    setMoving(null);
    try {
      let onConflict = 'ask';
      for (;;) {
        const r = await apiPost<any>('/api/files/move',
          { root, path: join(e.name), to_root: toRoot, to_path: toPath, on_conflict: onConflict },
          { admin: true, accept: (status, body) => !!takenBy(status, body) });
        const taken = takenBy(409, r);
        if (!taken) { queued(r, `move ${e.name}`); return; }
        const choice = await choose(e.name, taken, e.size);
        if (choice === 'skip') { setNote(`${e.name} stays where it is`); return; }
        onConflict = choice;
      }
    } catch (x: any) { setNote(`not asked · ${why(x)}`); }
  };

  const canReveal = (roots.d as any)?.reveal === true;
  const maxBytes = (roots.d as any)?.max_bytes;
  return (
    <Card title="FILES" live={roots.d ? 'live' : undefined} onReload={() => { roots.reload(); load(); }}
      sub={current ? `${current.label} · ${listing ? listing.entries.length : 0} shown${listing?.hidden ? ` · ${listing.hidden} hidden` : ''}` : null}>
      {roots.e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(roots.e)}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
        Only approved folders (<span style={mono}>NERVA_FILE_BROWSER_DIRS</span>). Credentials, keys, databases and hidden files are never shown. Rename, move, trash and delete become a card in the decision inbox.
        {maxBytes ? ` Limit ${humanSize(maxBytes)} per file.` : null}
      </div>
      {roots.d && !list.length && ((roots.d as any).supported === false
        ? <div style={{ fontSize: 'var(--n-fs-meta)' }}>This page does not work on this system.</div>
        : (
          <div style={{ fontSize: 'var(--n-fs-meta)' }}>
            {(roots.d as any).listed
              ? <p style={{ margin: '0 0 6px' }}>None of the folders you listed can be shown. A folder has to exist, be named by its full path, and hold neither Nerva's code nor keys or hidden data. The log of the hub says why each one was left out.</p>
              : <p style={{ margin: '0 0 6px' }}>No folder can be shown yet. Nerva's own folders workspace, outputs and reports appear here once something is saved in them.</p>}
            <p style={{ margin: 0 }}>To see a folder of yours, write its full path in the .env file of the hub, then restart the hub. Put {(roots.d as any).separator === ';' ? 'a semicolon' : 'a colon'} between two folders. For example:</p>
            <code data-testid="files-example" style={mono}>{(roots.d as any).separator === ';' ? 'NERVA_FILE_BROWSER_DIRS=D:\\Papers;D:\\Photos' : 'NERVA_FILE_BROWSER_DIRS=/srv/papers:/srv/photos'}</code>
          </div>
        ))}
      {list.length > 0 && (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
          <label htmlFor="files-root" style={{ fontSize: 'var(--n-fs-meta)' }}>Folder</label>
          <select id="files-root" value={root} onChange={(ev) => setRoot(ev.target.value)} style={inpS}>
            {list.map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
          </select>
          <nav aria-label="path" style={{ ...mono, fontSize: 'var(--n-fs-meta)' }}>
            <button className="tool-btn" onClick={() => load(root, '')}>{current?.label || '/'}</button>
            {crumbs.map((c, i) => (
              <span key={i}> / <button className="tool-btn" onClick={() => load(root, crumbs.slice(0, i + 1).join('/'))}>{c}</button></span>
            ))}
          </nav>
        </div>
      )}
      {err && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>refused · {err}</div>}
      {note && <div role="status" style={{ color: 'var(--ink-2)', fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>{note}</div>}
      {asked && <TakenName name={asked.name} size={asked.size} taken={asked.taken} onChoice={asked.answer} />}
      {moving && <MoveChooser key={moving.name} name={moving.name} roots={list} from={{ root, path }}
        onPick={(toRoot, toPath) => { void move(moving, toRoot, toPath); }} onClose={() => setMoving(null)} />}
      {root && (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
          <label htmlFor="files-upload" style={{ fontSize: 'var(--n-fs-meta)' }}>Upload</label>
          <input id="files-upload" type="file" multiple ref={fileInput} onChange={(ev) => { void upload(ev.target.files); }} style={{ fontSize: 'var(--n-fs-meta)' }} />
          <label htmlFor="files-mkdir" style={{ fontSize: 'var(--n-fs-meta)' }}>New folder</label>
          <input id="files-mkdir" value={folder} onChange={(ev) => setFolder(ev.target.value)} style={{ ...inpS, width: 120 }} />
          <button className="tool-btn" onClick={mkdir} disabled={!folder.trim()}>make</button>
        </div>
      )}
      {listing && (
        <div role="region" aria-label="drop files here to upload" tabIndex={0}
          onPaste={(ev) => { const files = pastedFiles(ev.clipboardData); if (files.length) { ev.preventDefault(); void upload(files); } }}
          onDragOver={(ev) => { ev.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(ev) => { ev.preventDefault(); setDragging(false); void upload(ev.dataTransfer?.files || null); }}
          style={{ border: `1px dashed ${dragging ? 'var(--accent-light)' : 'transparent'}`, borderRadius: 4 }}>
        <ul aria-label="files" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {path && (
            <li style={{ padding: '4px 0', borderBottom: '1px solid var(--panel-line)' }}>
              <button className="tool-btn" onClick={() => load(root, crumbs.slice(0, -1).join('/'))}>.. up</button>
            </li>
          )}
          {listing.entries.map((e) => (
            <li key={e.name} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '4px 0', borderBottom: '1px solid var(--panel-line)', flexWrap: 'wrap' }}>
              <button className="tool-btn" onClick={() => open(e)} aria-label={`open ${e.name}`}>{e.kind === 'dir' ? '▸ ' : ''}{e.name}</button>
              {e.kind !== 'file' && <Tag>{e.kind}</Tag>}
              {e.hard_link && <Tag c="var(--amber)">hard link · not readable</Tag>}
              <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{humanSize(e.size)}</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
                {e.kind === 'file' && <button className="tool-btn" onClick={() => download(e)}>download</button>}
                {canReveal && (e.kind === 'file' || e.kind === 'dir')
                  && <button className="tool-btn" onClick={() => reveal(e)}>show in folder</button>}
                {renaming === e.name ? (
                  <>
                    <label htmlFor={`rename-${e.name}`} style={{ fontSize: 'var(--n-fs-meta)' }}>to</label>
                    <input id={`rename-${e.name}`} value={newName} onChange={(ev) => setNewName(ev.target.value)} style={{ ...inpS, width: 120 }} />
                    <button className="tool-btn" onClick={() => rename(e)} disabled={!newName.trim()}>ask</button>
                    <button className="tool-btn" onClick={() => { setRenaming(null); setNewName(''); }}>cancel</button>
                  </>
                ) : (
                  <button className="tool-btn" onClick={() => { setRenaming(e.name); setNewName(e.name); }}>rename…</button>
                )}
                {(e.kind === 'file' || e.kind === 'dir') && !e.hard_link
                  && <button className="tool-btn" onClick={() => setMoving(e)}>move…</button>}
                {(e.kind === 'file' || e.kind === 'dir') && <button className="tool-btn" onClick={() => trash(e)}>to trash…</button>}
                {e.kind !== 'other' && <button className="tool-btn" title="for good, not to the trash" onClick={() => remove(e)}>delete…</button>}
              </span>
            </li>
          ))}
          {!listing.entries.length && <li style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>empty</li>}
          {listing.truncated && <li style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>more entries than shown</li>}
        </ul>
        </div>
      )}
      {preview && (
        <div role="region" style={{ marginTop: 8 }} aria-label="preview">
          <button className="tool-btn" style={{ marginBottom: 6 }}
            onClick={() => { remember({ open: true, file: preview }); navigatePage('/v2/chat'); }}>show beside the conversation</button>
          <FilePreview key={`${preview.root} ${preview.path}`} target={preview} />
        </div>
      )}
    </Card>
  );
}
