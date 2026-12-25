/* H619 — a skill out of one of the owner's documents, for the agents the owner names.

   The hub makes the whole skill and shows it before anything is installed: every file, and what
   changes when an earlier version is in use. An approval names the address of what was shown. A
   skill can be withdrawn: every conversation stops using it and its files wait for review. */
import React, { useRef, useState } from 'react';
import { State, Tag, arr, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { apiGet, apiPost } from '../api/client';
import { navigateHud } from '../hud-routing';
import { ReviewView, visible, type Review } from './skill-offers';

export const DOCUMENTS_PATH = '/api/skill-documents';
const META: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const COLUMN: React.CSSProperties = { display: 'flex', flexDirection: 'column', gap: 3 };
type Words = { title: string; description: string; steps: string };

/** The bytes of a file as base64. */
export function fileData(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^[^,]*,/, ''));
    reader.onerror = () => reject(new Error('the file could not be read'));
    reader.readAsDataURL(file);
  });
}

export function DocumentSkills({ demo, onChanged }: { demo: boolean; onChanged: () => void }) {
  const { d, e, loading, reload } = useApi(DOCUMENTS_PATH, true, true);
  const known = useApi('/api/agents');
  const agents = arr(known.d, 'agents').filter((a) => typeof a?.id === 'string' && a.enabled !== false && a.status !== 'retired' && a.status !== 'disabled');
  const [chosen, setChosen] = useState<string[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const [words, setWords] = useState<Words | null>(null);       // null: what the document itself offers
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const picker = useRef<HTMLInputElement>(null);
  const formats = arr(d, 'formats').map(String);
  const limit = Number((d as any)?.limits?.bytes) || 0;

  // What is shown is what is approved: another word, file or agent needs another preview.
  const edited = (work: () => void) => { work(); setReview(null); setMsg(''); };
  const run = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setMsg('');
    try { await work(); } catch (err: any) { setMsg(refusalReason(err, err?.message || 'the hub did not answer')); }
    setBusy(false);
  };
  const preview = () => run(async () => {
    if (!file) return;
    if (limit && file.size > limit) { setMsg(`${file.name} is larger than ${Math.floor(limit / 2 ** 20)} MB`); return; }
    const steps = words?.steps.split('\n').map((line) => line.trim()).filter(Boolean);
    const r: any = await apiPost(DOCUMENTS_PATH, { filename: file.name, data: await fileData(file), agents: chosen,
      ...(words ? { title: words.title, description: words.description, steps } : {}) }, { admin: true });
    setWords({ title: String(r.title), description: String(r.description), steps: arr(r, 'steps').join('\n') });
    if (r.status === 'already_here') { setReview(null); setMsg(String(r.message)); } else setReview(r);
    reload();
  });
  const decide = (decision: 'approve' | 'reject') => run(async () => {
    if (!review) return;
    const r: any = await apiPost(`${DOCUMENTS_PATH}/${encodeURIComponent(review.id)}`, { decision, address: review.address,
      ...(decision === 'approve' && review.local ? { replace: review.local } : {}) }, { admin: true });
    setReview(null);
    if (decision === 'approve') { setFile(null); setWords(null); if (picker.current) picker.current.value = ''; }
    setMsg(decision === 'reject' ? `${review.folder}: the draft is gone`
      : `${review.folder}: ${r?.active ? 'installed and in use' : r?.message || 'installed, not in use'}${r?.kept_copy ? `. The old version is kept in ${r.kept_copy}` : ''}`);
    reload(); onChanged();
  });
  const withdraw = (folder: string) => run(async () => {
    const r: any = await apiPost(`/api/skill-documents/skills/${encodeURIComponent(folder)}/withdraw`, {}, { admin: true });
    setMsg(`${folder} is out of use in every conversation${r?.other_hubs ? '; your other hubs hear of it at the next sync' : ''}`
      + (r?.recorded === false ? '. The skill ledger could not record it' : ''));
    reload(); onChanged();
  });
  const open = (id: string) => run(async () => {
    setReview(await apiGet<Review>(`${DOCUMENTS_PATH}/${encodeURIComponent(id)}`, { admin: true }));
  });

  return (
    <div>
      <div style={META}>
        Nerva puts the whole text of a document into a skill and shows it to you first. Only the agents you choose are
        shown the skill; an agent that uses a cloud model sends the parts it opens to that model.
      </div>
      <State e={e} loading={loading && !d} n={1} />
      <div style={{ ...COLUMN, marginTop: 6 }}>
        <label style={META}>document{formats.length > 0 && ` (${formats.join(', ')})`}
          <input ref={picker} type="file" accept={formats.join(',')} disabled={demo || busy} style={{ display: 'block' }}
            onChange={(ev) => { const next = ev.target.files?.[0] || null; edited(() => { setFile(next); setWords(null); }); }} />
        </label>
        <fieldset disabled={demo || busy} style={{ border: 0, padding: 0, margin: 0, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <legend style={META}>agents it is for</legend>
          {agents.map((a) => (
            <label key={a.id} style={{ ...META, display: 'flex', gap: 4 }}>
              <input type="checkbox" checked={chosen.includes(a.id)}
                onChange={(ev) => edited(() => setChosen(ev.target.checked ? [...chosen, a.id] : chosen.filter((id) => id !== a.id)))} />
              {a.name || a.id}
            </label>
          ))}
        </fieldset>
        {words && <>
          <label style={{ ...META, ...COLUMN }}>title (one title is one skill)
            <input value={words.title} maxLength={80} disabled={busy} style={inpS} onChange={(ev) => edited(() => setWords({ ...words, title: ev.target.value }))} />
          </label>
          <label style={{ ...META, ...COLUMN }}>when to use it
            <input value={words.description} maxLength={300} disabled={busy} style={inpS} onChange={(ev) => edited(() => setWords({ ...words, description: ev.target.value }))} />
          </label>
          <label style={{ ...META, ...COLUMN }}>steps, one on each line (none: the agent looks the answer up in the document)
            <textarea value={words.steps} rows={5} disabled={busy} style={inpS} onChange={(ev) => edited(() => setWords({ ...words, steps: ev.target.value }))} />
          </label>
        </>}
        <div><button type="button" className="tool-btn" disabled={demo || busy || !file || !chosen.length} onClick={preview}>
          {words ? 'preview again' : 'preview the skill'}</button></div>
      </div>
      {review && <ReviewView made offer={review} busy={busy} onApprove={() => decide('approve')} onReject={() => decide('reject')} />}
      {msg && <div role="status" style={{ ...META, color: 'var(--accent-light)', marginTop: 6 }}>{visible(msg)}</div>}
      {arr(d, 'waiting').filter((row) => row.id !== review?.id).map((row) => (
        <div key={row.id} style={{ ...META, display: 'flex', gap: 8, alignItems: 'center' }}>
          <span style={mono}>{row.folder}</span> a draft from {visible(String(row.source_label))} waits for you
          <button type="button" className="tool-btn" disabled={demo || busy} onClick={() => open(row.id)}>read {row.folder}</button>
        </div>
      ))}
      {arr(d, 'skills').map((row) => (
        <div key={row.folder} data-testid="document-skill" style={{ ...META, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={mono}>{row.folder}</span> {row.version} · from {visible(String(row.document?.name))} · for {arr(row, 'agents').join(', ')}
          {row.came_from && <Tag>{`sent by ${visible(String(row.came_from))}`}</Tag>}
          {row.in_use
            ? <button type="button" className="tool-btn" disabled={demo || busy} onClick={() => withdraw(row.folder)}>withdraw {row.folder}</button>
            : <><Tag c="var(--amber)">not in use</Tag>
                <button type="button" className="tool-btn" onClick={() => navigateHud('/v2/console/pending-skills')}>review it to use it again</button></>}
        </div>
      ))}
    </div>
  );
}
