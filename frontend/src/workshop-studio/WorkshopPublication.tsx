import React, { useEffect, useState } from 'react';
import { appUrl } from '../base-path';
import { getAdminToken, namedWrite } from '../api/client';
import { pageOriginHeaders } from '../api/page-origin';
import { inTime, isLate } from '../api/read-limit';
import './WorkshopPublication.css';
import { defineStrings } from '../frame/strings';

type Frozen = { snapshot_id: string; preview: { sha256: string; title: string; bytes: number } };
type Recipient = { id: number; name: string; email: string };
type Publication = { id: number; board_id: string; title: string; current_revision_id: number | null; generation: number; sha256: string | null };
type Revision = { id: number; sha256: string; approved_at: number | null; preview: { title: string; bytes: number } };
type Detail = Publication & { revisions: Revision[]; grants: (Recipient & { revoked_at: number | null })[] };
type Draft = { publication_id: number; revision_id: number; sha256: string; expected_current_revision_id: number | null; expected_generation: number };
type Session = { authenticated: boolean; csrf_token?: string };

const endpoint = '/api/workspace/workshop-publications';
const recipientsEndpoint = '/api/workspace/workshop-publications/recipients';

async function workspaceRequest<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const session = await inTime(async (signal) => {
    const answer = await fetch(appUrl('/api/workspace/session'),
      { headers: pageOriginHeaders(), credentials: 'same-origin', cache: 'no-store', signal });
    if (!answer.ok) throw new Error('Workspace unavailable');
    return await answer.json() as Session;
  });
  if (!session.authenticated) throw new Error('Sign in to Nerva Workspace first');
  const adminToken = getAdminToken();
  const headers: Record<string, string> = { ...pageOriginHeaders(), ...(adminToken ? { 'X-Admin-Token': adminToken } : {}) };
  if (method !== 'GET') {
    headers['Content-Type'] = 'application/json';
    headers['X-CSRF-Token'] = session.csrf_token || '';
  }
  const init: RequestInit = { method, credentials: 'same-origin', cache: 'no-store',
    headers,
    body: body === undefined ? undefined : JSON.stringify(body) };
  const answered = async (response: Response) => {
    if (!response.ok) {
      const error = await response.json().catch(() => ({})) as { error?: string };
      throw new Error(error.error || `HTTP ${response.status}`);
    }
    return response.json() as Promise<T>;
  };
  // A read ends in time, its answer included. A write has no limit: it may be done already.
  if (method === 'GET') return inTime(async (signal) => answered(await fetch(appUrl(path), { ...init, signal })));
  return answered(await namedWrite(method, path, fetch(appUrl(path), init)));
}

const words = defineStrings({
  en: { title: 'Named Workspace publication', signIn: 'Sign in to Workspace in this browser to choose named recipients.',
    choose: 'Recipients', create: 'Create private draft', revision: 'Add a revision to',
    request: 'Request approval for reviewed digest', published: 'Approval request submitted. An administrator can decide it in Workspace.',
    immediate: 'Revision approved and available to named recipients.', refresh: 'Refresh publications',
    rollback: 'Request rollback to this approved revision', revoke: 'Revoke future access',
    copies: 'Revocation stops future Workspace access. Copies already downloaded remain with their holders.',
    office: 'Browser saved Office originals and edited binaries are outside this snapshot.',
    none: 'No Workspace publications for this board.',
    late: 'Nerva did not answer in time. Refresh the publications to try again.',
  },
  ro: { title: 'Publicare către persoane din Workspace', signIn: 'Conectează-te la Workspace în acest browser pentru a alege destinatari numiți.',
    choose: 'Destinatari', create: 'Creează ciornă privată', revision: 'Adaugă o revizie la',
    request: 'Cere aprobarea pentru digestul verificat', published: 'Cererea de aprobare a fost trimisă. Un administrator o poate decide în Workspace.',
    immediate: 'Revizia a fost aprobată și este disponibilă destinatarilor numiți.', refresh: 'Reîncarcă publicările',
    rollback: 'Cere revenirea la această revizie aprobată', revoke: 'Revocă accesul viitor',
    copies: 'Revocarea oprește accesul viitor din Workspace. Copiile deja descărcate rămân la deținători.',
    office: 'Originalele Office și fișierele editate salvate în browser nu sunt în această copie.',
    none: 'Nu există publicări Workspace pentru această planșă.',
    late: 'Nerva nu a răspuns la timp. Reîncarcă publicările ca să încerci din nou.',
  },
});

export function WorkshopPublicationOwner({ boardId, frozen, lang }: { boardId: string; frozen: Frozen | null; lang: string }) {
  const s = lang === 'ro' ? words.ro : words.en;
  const [recipients, setRecipients] = useState<Recipient[]>([]);
  const [chosen, setChosen] = useState<number[]>([]);
  const [publications, setPublications] = useState<Publication[]>([]);
  const [target, setTarget] = useState<number | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [unread, setUnread] = useState(false);   // the list did not arrive: nothing is known of it
  const [message, setMessage] = useState('');

  const refresh = async () => {
    const [users, items] = await Promise.all([
      workspaceRequest<{ users: Recipient[] }>(recipientsEndpoint),
      workspaceRequest<{ items: Publication[] }>(endpoint),
    ]);
    setRecipients(users.users);
    setPublications(items.items.filter((item) => item.board_id === boardId));
    setUnread(false);
    if (target !== null) setDetail(await workspaceRequest<Detail>(`${endpoint}/${target}`));
  };
  useEffect(() => {
    let active = true;
    Promise.all([workspaceRequest<{ users: Recipient[] }>(recipientsEndpoint),
      workspaceRequest<{ items: Publication[] }>(endpoint)])
      .then(([users, items]) => { if (active) { setRecipients(users.users); setPublications(items.items.filter((item) => item.board_id === boardId)); } })
      .catch((reason) => { if (active) { setUnread(isLate(reason)); setError(isLate(reason) ? s.late : s.signIn); } });
    return () => { active = false; };
  }, [boardId, s.signIn, s.late]);
  useEffect(() => { setDraft(null); }, [frozen?.snapshot_id]);

  const action = async (run: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setError(''); setMessage('');
    try { await run(); } catch (reason) { setError(isLate(reason) ? s.late : (reason as Error).message); }
    finally { setBusy(false); }
  };
  const create = () => void action(async () => {
    if (!frozen) return;
    const body = { snapshot_id: frozen.snapshot_id, expected_sha256: frozen.preview.sha256, board_id: boardId,
      ...(target === null ? { recipient_ids: chosen } : {}) };
    const item = await workspaceRequest<Draft>(target === null ? endpoint : `${endpoint}/${target}/revisions`, 'POST', body);
    setDraft(item); await refresh();
  });
  const activate = (item: Draft) => void action(async () => {
    const result = await workspaceRequest<{ status: string }>(`${endpoint}/${item.publication_id}/activate`, 'POST', {
      revision_id: item.revision_id, sha256: item.sha256,
      expected_current_revision_id: item.expected_current_revision_id,
      expected_generation: item.expected_generation,
    });
    setDraft(null); setMessage(result.status === 'approved' ? s.immediate : s.published);
    await refresh();
  });
  const selectPublication = (id: number | null) => void action(async () => {
    setTarget(id); setDetail(id === null ? null : await workspaceRequest<Detail>(`${endpoint}/${id}`));
  });
  const revoke = (id: number) => void action(async () => {
    if (target === null) return;
    await workspaceRequest(`${endpoint}/${target}/recipients/${id}/revoke`, 'POST', {});
    setDetail(await workspaceRequest<Detail>(`${endpoint}/${target}`));
    setMessage(s.copies);
  });

  return <section className="n-ws-publication" aria-label={s.title}>
    <h4>{s.title}</h4>
    <p>{s.copies} {s.office}</p>
    <p><a href={appUrl('/workspace/')} target="_blank" rel="noopener noreferrer">Workspace</a> ·
      {' '}<a href={appUrl('/workspace/workshop-publications')} target="_blank" rel="noopener noreferrer">{s.title}</a></p>
    <button type="button" className="n-btn" disabled={busy} onClick={() => void action(refresh)}>{s.refresh}</button>
    <label>{s.revision}{' '}
      <select value={target ?? ''} onChange={(event) => selectPublication(event.target.value ? Number(event.target.value) : null)}>
        <option value="">{s.create}</option>
        {publications.map((item) => <option key={item.id} value={item.id}>{item.title} · #{item.id}</option>)}
      </select>
    </label>
    {target === null && <fieldset><legend>{s.choose}</legend>{recipients.map((person) =>
      <label key={person.id}><input type="checkbox" checked={chosen.includes(person.id)} onChange={(event) =>
        setChosen((current) => event.target.checked ? [...current, person.id] : current.filter((id) => id !== person.id))} />
        {person.name} ({person.email})</label>)}</fieldset>}
    {frozen && <button type="button" className="n-btn" disabled={busy || (target === null && chosen.length === 0)} onClick={create}>
      {target === null ? s.create : s.revision}</button>}
    {draft && <div><p>{draft.sha256}</p><button type="button" className="n-btn n-btn--primary" disabled={busy} onClick={() => activate(draft)}>{s.request}</button></div>}
    {detail && <div><p>{detail.title} · #{detail.id} · {detail.current_revision_id ?? 'draft'}</p>
      <ul>{detail.revisions.map((revision) => <li key={revision.id}>
        #{revision.id} · <code>{revision.sha256}</code> · {revision.approved_at ? 'approved' : 'draft'}
        {revision.approved_at && revision.id !== detail.current_revision_id &&
          <button type="button" className="n-btn" disabled={busy} onClick={() => activate({ publication_id: detail.id,
            revision_id: revision.id, sha256: revision.sha256, expected_current_revision_id: detail.current_revision_id,
            expected_generation: detail.generation })}>{s.rollback}</button>}
      </li>)}</ul>
      <ul>{detail.grants.map((person) => <li key={person.id}>{person.name} ({person.email}) · {person.revoked_at ? 'revoked' :
        <button type="button" className="n-btn" disabled={busy} onClick={() => revoke(person.id)}>{s.revoke}</button>}</li>)}</ul>
    </div>}
    {publications.length === 0 && !unread && <p>{s.none}</p>}
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
  </section>;
}
