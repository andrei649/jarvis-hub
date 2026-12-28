/* Backends of the owner's own, on the Integrations page (H517): one list for pictures, videos, searches,
   speech, browsers and other machines, wherever each of them is registered.

   A picture, video or search program is registered here by its address (`POST /api/admin/media/backends`);
   nothing is sent to it then. Searches and videos go to one only after "use": the hub first says what it
   will receive and at which address (409 `acknowledge`), and that sentence stands above the yes. The other
   kinds keep their own registration, so their rows only say where that is. */
import React, { useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Card, Tag, inpS, mono, note, useApi } from '../panel-kit';

export const OWN_BACKENDS_PATH = '/api/admin/media/backends';

export type OwnBackend = { kind: string; name: string; protocol: string; url: string; models: string[]; source: string;
  removable: boolean; ready: boolean; reason: string; chosen: boolean | null };
type KindRow = { kind: string; how: string; registers_here: boolean; problem: string; choice_in_env: boolean; backends: OwnBackend[] };

const small = { fontSize: 'var(--n-fs-meta)' } as const;
const TITLES: Record<string, string> = { image: 'Pictures', video: 'Videos', web: 'Web search', tts: 'Speech out', stt: 'Speech in',
  browser: 'Browser', terminal: 'Terminal' };
const EXAMPLES: Record<string, string> = { image: 'http://127.0.0.1:8010', video: 'http://127.0.0.1:8020', web: 'http://192.168.1.20:8030/search' };

/** Why the hub did not do it, in its own sentence. */
function why(err: any): string {
  const detail = err?.body?.detail;
  return typeof detail === 'string' && detail.trim() ? detail.trim() : 'The hub did not take it.';
}

function BackendRow({ row, inEnv, onChanged }: { row: OwnBackend; inEnv: boolean; onChanged: () => void }) {
  const [asks, setAsks] = useState('');
  const [said, setSaid] = useState('');
  const [busy, setBusy] = useState(false);
  const use = (acknowledge: boolean) => {
    setBusy(true); setSaid('');
    apiPost(`/api/admin/media/backends/${row.kind}/${row.name}/use`, { acknowledge }, { admin: true })
      .then(() => { setAsks(''); onChanged(); })
      .catch((err: any) => { if (err?.body?.error === 'acknowledge') setAsks(why(err)); else setSaid(why(err)); })
      .finally(() => setBusy(false));
  };
  const remove = () => apiDelete(`/api/admin/media/backends/${row.kind}/${row.name}`, { admin: true })
    .then((answer: any) => { setSaid(answer?.note || ''); onChanged(); })
    .catch((err: any) => setSaid(why(err)));
  return (
    <li aria-label={`${TITLES[row.kind] || row.kind} ${row.name}`} style={{ padding: '4px 0', ...small }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <b>{row.name}</b>
        {row.url && <span style={mono}>{row.url}</span>}
        {row.models.length > 0 && <span style={{ color: 'var(--ink-2)' }}>{row.models.join(', ')}</span>}
        <Tag c={row.ready ? 'var(--green)' : 'var(--ink-2)'}>{row.ready ? (row.chosen ? 'in use' : 'can be used') : 'not used'}</Tag>
        {row.chosen === false && !inEnv && !asks && <button className="tool-btn" disabled={busy} onClick={() => use(false)}
          aria-label={`use ${row.name}`}>{row.kind === 'web' ? 'use for searches' : 'use for videos'}</button>}
        {row.removable && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="remove" ariaLabel={`remove ${row.name}`} onConfirm={remove} />}
      </div>
      {row.reason && <div style={{ color: 'var(--ink-2)' }}>{row.reason}</div>}
      {asks && <div role="group" aria-label={`before ${row.name} is used`} style={{ marginTop: 4 }}>
        {asks}{' '}
        <button className="tool-btn" disabled={busy} onClick={() => use(true)}>I understand, use it</button>{' '}
        <button className="tool-btn" disabled={busy} onClick={() => setAsks('')}>cancel</button>
      </div>}
      {said && <div role="alert" style={{ color: 'var(--amber)' }}>{said}</div>}
    </li>
  );
}

function Register({ onChanged }: { onChanged: () => void }) {
  const [kind, setKind] = useState('web');
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [models, setModels] = useState('');
  const [said, setSaid] = useState('');
  const [busy, setBusy] = useState(false);
  const send = (ev: React.FormEvent) => {
    ev.preventDefault(); setBusy(true); setSaid('');
    const named = kind === 'web' ? [] : models.split(',').map((one) => one.trim()).filter(Boolean);
    apiPost(OWN_BACKENDS_PATH, { kind, name: name.trim(), url: url.trim(), models: named }, { admin: true })
      .then(() => {
        setSaid(kind === 'image' ? `${name.trim()} is registered.` : `${name.trim()} is registered. Nothing goes to it until you choose it.`);
        setName(''); setUrl(''); setModels(''); onChanged();
      })
      .catch((err: any) => setSaid(why(err)))
      .finally(() => setBusy(false));
  };
  return (
    <form aria-label="register a backend" onSubmit={send} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 8, ...small }}>
      <label htmlFor="own-backend-kind">For</label>
      <select id="own-backend-kind" value={kind} onChange={(ev) => setKind(ev.target.value)} style={inpS}>
        {['web', 'image', 'video'].map((one) => <option key={one} value={one}>{TITLES[one]}</option>)}
      </select>
      <label htmlFor="own-backend-name">Name</label>
      <input id="own-backend-name" value={name} onChange={(ev) => setName(ev.target.value)} spellCheck={false} style={inpS} />
      <label htmlFor="own-backend-url">Address</label>
      <input id="own-backend-url" value={url} placeholder={EXAMPLES[kind]} onChange={(ev) => setUrl(ev.target.value)} spellCheck={false} style={{ ...inpS, minWidth: 220 }} />
      {kind !== 'web' && <>
        <label htmlFor="own-backend-models">Models, with commas</label>
        <input id="own-backend-models" value={models} onChange={(ev) => setModels(ev.target.value)} spellCheck={false} style={inpS} />
      </>}
      <button className="tool-btn" type="submit" disabled={busy || !name.trim() || !url.trim() || (kind !== 'web' && !models.trim())}>register</button>
      {said && <div role="status" style={{ flexBasis: '100%' }}>{said}</div>}
    </form>
  );
}

function Listed({ onChanged }: { onChanged: () => void }) {
  const { d, e, reload } = useApi(OWN_BACKENDS_PATH, true, true);
  const kinds: KindRow[] = Array.isArray((d as any)?.kinds) ? (d as any).kinds : [];
  const changed = () => { reload(); onChanged(); };
  return <>
    {e && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>The list could not be loaded: {String(e)}</div>}
    {kinds.map((one) => (
      <section key={one.kind} aria-label={TITLES[one.kind] || one.kind} style={{ borderTop: '1px solid var(--panel-line)', padding: '5px 0' }}>
        <h3 style={{ margin: 0, fontSize: 'var(--n-fs-label)' }}>{TITLES[one.kind] || one.kind}</h3>
        <div style={{ ...small, color: 'var(--ink-2)' }}>{one.how}</div>
        {one.problem && <div role="alert" style={{ ...small, color: 'var(--amber)' }}>{one.problem}</div>}
        {one.choice_in_env && <div style={{ ...small, color: 'var(--ink-2)' }}>Which one is used is set in the .env file, change it there.</div>}
        <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {one.backends.map((row) => <BackendRow key={row.name} row={row} inEnv={one.choice_in_env} onChanged={changed} />)}
        </ul>
        {!one.backends.length && !one.problem && <div style={small}>none of your own</div>}
      </section>
    ))}
    {d && <Register onChanged={changed} />}
  </>;
}

export function OwnBackends({ onChanged }: { onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Card title="YOUR OWN MEDIA BACKENDS">
      <div style={{ ...note, color: 'var(--ink-2)', marginBottom: 6 }}>
        A program that somebody else wrote can search, make pictures and videos, speak, listen, browse or run commands for Nerva.
      </div>
      <button className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'hide them' : 'show and register them'}</button>
      {open && <Listed onChanged={onChanged} />}
    </Card>
  );
}
