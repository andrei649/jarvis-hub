/* H244 — what identifies an agent at a glance, in its Dossier: the picture the owner gave it, the
   folder of its persona and how many skills it can use (its description has a section of its own).

     GET    /api/agents/{id}/picture         {agent, picture: {digest, data_url} | null}
     PUT    /api/admin/agents/{id}/picture   {data_url} of a PNG, JPEG or WebP
     DELETE /api/admin/agents/{id}/picture

   The roster row carries only the picture's digest, so the picture is asked for once and again
   only after it changed. The hub keeps a small copy of the pixels, not the file. */
import React, { useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPut } from './api/client';
import { MONO } from './theme/type';

const small = { fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const PICTURE = /^data:image\/png;base64,[A-Za-z0-9+/=]+$/;
const path = (id: string) => '/api/admin/agents/' + encodeURIComponent(id) + '/picture';

/** The picture of an agent, or what stands for it (its glyph) until there is one. */
export function AgentPicture({ id, digest, size, children }: { id: string; digest?: string | null; size: number; children: React.ReactNode }) {
  const [src, setSrc] = useState('');
  useEffect(() => {
    setSrc('');
    if (!digest) return;
    let alive = true;
    apiGet<any>('/api/agents/' + encodeURIComponent(id) + '/picture')
      .then((r) => { const found = r?.picture?.data_url; if (alive && typeof found === 'string' && PICTURE.test(found)) setSrc(found); })
      .catch(() => {});                     // the glyph stays
    return () => { alive = false; };
  }, [id, digest]);
  return src ? <img src={src} alt="" width={size} height={size} style={{ objectFit: 'cover', borderRadius: 4, display: 'block' }} /> : <>{children}</>;
}

function readFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

export function AgentCard({ agent, onPicture }: { agent: any; onPicture: (digest: string | null) => void }) {
  const chooser = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const change = async (work: () => Promise<any>, said: string) => {
    setBusy(true); setNote('');
    try {
      const reply = await work();
      onPicture(typeof reply?.picture === 'string' ? reply.picture : null);
      setNote(said);
    } catch (err: any) {
      const detail = err?.body?.detail;
      setNote(`not changed: ${typeof detail === 'string' && detail ? detail : 'the hub did not take it'}`);
    } finally { setBusy(false); }
  };
  const chosen = async (file?: File) => {
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) { setNote('not changed: choose a picture under 4 MB'); return; }
    await change(async () => apiPut(path(agent.id), { data_url: await readFile(file) }, { admin: true }), 'picture saved');
    if (chooser.current) chooser.current.value = '';
  };
  const skills = agent.skill_count;
  return (
    <div style={{ display: 'grid', gap: 6 }}>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        <input ref={chooser} type="file" hidden accept="image/png,image/jpeg,image/webp" aria-label="Picture file"
          onChange={(ev) => { void chosen(ev.target.files?.[0]); }} />
        <button className="tool-btn" disabled={busy} onClick={() => chooser.current?.click()}>{agent.picture ? 'Change picture' : 'Give it a picture'}</button>
        {agent.picture && <button className="tool-btn" disabled={busy} onClick={() => change(() => apiDelete(path(agent.id), { admin: true }), 'picture removed')}>Remove picture</button>}
        {typeof skills === 'number' && <span style={small}>{skills} skill{skills === 1 ? '' : 's'}</span>}
      </div>
      {agent.path && <div style={{ ...small, ...MONO, overflowWrap: 'anywhere' }}>{agent.path}</div>}
      {note && <div role="status" style={small}>{note}</div>}
    </div>
  );
}
