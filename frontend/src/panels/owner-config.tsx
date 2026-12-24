/* H268 / H632 — Settings → Configuration.

   One box that changes any value by its name: a provider key, a connected account's
   credential, a channel's setting, a plain variable of the .env file, a setting. The hub
   (`/api/admin/config/*`) decides where the value belongs, checks it and answers whether the
   running hub needs a restart; `nerva config set` does the same in a terminal.

   - A name the hub lists as a secret, and any name it does not list (which may be a mistyped
     one), is typed into a password box. A typed value is cleared once it is sent, and when the
     name changes; the hub never sends a secret back.
   - When the hub asks for the owner's word first (a vendor that may train on prompts, a paid
     service, one key several providers share), its reason is shown and one button sends the
     same value again with it.
   - "reload files and keys" has the running hub take what was written outside it.
   - Below: this profile's values that differ from the defaults and the source of each, the
     names in a .env file this build does not declare, and which file each agent is given when. Locations are
     names (<data root>), secrets are "set". */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Card, State, arr, asLive, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { DeviceSignIn } from './device-sign-in';
import { docHref } from './docs';

export const NAMES_PATH = '/api/admin/config/names';
export const VALUE_PATH = '/api/admin/config/value';
export const UNSET_PATH = '/api/admin/config/unset';
export const RELOAD_PATH = '/api/admin/config/reload';
export const MAP_PATH = '/api/admin/config/map';

type NameRow = { name: string; secret: boolean; set: boolean; value?: string | null; source: string | null;
  restart_required: boolean; applies: string; purpose: string; choices: string[] };
type Refusal = { text: string; needs: string[]; closest: string };

const small = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

/** The hub's sentence, not its code; the reasons of a refused setting; else the status. */
export function refusalOf(err: any): Refusal {
  const body = err?.body || {};
  const detail = typeof body.detail === 'string' && body.detail ? body.detail : '';
  const listed = Array.isArray(body.details) ? body.details.map(String).join('; ') : '';
  return { text: detail || listed || refusalReason(err, 'refused'), needs: Array.isArray(body.needs) ? body.needs.map(String) : [],
    closest: typeof body.did_you_mean === 'string' ? body.did_you_mean : '' };
}

export function OwnerConfig() {
  const { d, e, loading, reload } = useApi(NAMES_PATH, true, true);
  const view = useApi(MAP_PATH, true, true);
  const [name, setName] = useState('');
  const [value, setValue] = useState('');
  const [done, setDone] = useState('');
  const [refused, setRefused] = useState<Refusal | null>(null);
  const [busy, setBusy] = useState(false);
  const rows: NameRow[] = arr(d, 'names');
  const waiting: string[] = arr(d, 'pending_restart');
  const row = rows.find((r) => r.name === name.trim());
  const secret = row ? row.secret : true;

  const pick = (next: string) => { setName(next); setValue(''); setDone(''); setRefused(null); };
  const after = () => { reload(); view.reload(); };
  const failed = (err: any) => { setDone(''); setRefused(refusalOf(err)); };
  const set = (flags: Record<string, true> = {}) => {
    const wanted = name.trim();
    if (!wanted || value === '' || busy) return;
    setBusy(true); setRefused(null); setDone('');
    apiPut(VALUE_PATH, { name: wanted, value, ...flags }, { admin: true })
      .then((r: any) => {
        setValue('');
        if (r?.pending != null) { setDone(`${r?.name || wanted} · ${r?.applies || ''}`); after(); return; }
        const where = r?.changed === false ? 'already set' : 'set';
        setDone(`${r?.name || wanted} ${where} in ${r?.stored_in || 'the hub'} · ${r?.applies || ''}`
          + (r?.outranked_by ? ` · ${r.outranked_by} is set and wins over it` : ''));
        after();
      })
      .catch(failed).finally(() => setBusy(false));
  };
  const unset = () => apiPost(UNSET_PATH, { name: name.trim() }, { admin: true })
    .then((r: any) => {
      setRefused(null);
      setDone(r?.pending != null ? `${r?.name || name} · ${r?.applies || ''}` : r?.changed === false ? `${r?.name || name} was not set in any file or store`
        : `${r?.name || name} taken out of ${r?.stored_in || 'the hub'} · ${r?.applies || ''}`);
      after();
      return true;
    })
    .catch((err) => { failed(err); return true; });
  const rereadFiles = () => apiPost(RELOAD_PATH, {}, { admin: true })
    .then((r: any) => {
      setRefused(null);
      setDone([`${plural(Number(r?.count) || 0, 'value')} reloaded`,
        arr(r, 'changed').length ? `changed: ${arr(r, 'changed').join(', ')}` : '',
        arr(r, 'removed').length ? `removed: ${arr(r, 'removed').join(', ')}` : '',
        arr(r, 'unread').length ? `not read again (a link, a pipe or unreadable): ${arr(r, 'unread').join(', ')}` : '',
        arr(r, 'needs_restart').length ? `restart the hub to apply: ${arr(r, 'needs_restart').join(', ')}` : ''].filter(Boolean).join(' · '));
      after();
    })
    .catch(failed);

  const box = { ...inpS, ...mono, fontSize: 'var(--n-fs-meta)' };
  return <Card title="CONFIGURATION" live={asLive(d)} sub={rows.length ? `${rows.filter((r) => r.set).length} of ${rows.length} set` : null} onReload={after}>
    <State e={e} loading={loading} n={rows.length} />
    <div style={small}>Change one value by its name. A secret goes to the encrypted store, a plain value to its file.</div>
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', margin: '6px 0' }}>
      <input aria-label="name to change" list="owner-config-names" value={name} placeholder="EXA_API_KEY, NERVA_PORT…" autoComplete="off" spellCheck={false}
        onChange={(ev) => pick(ev.target.value)} style={{ ...box, flex: '1 1 200px', width: 'auto' }} />
      <datalist id="owner-config-names">{rows.map((r) => <option key={r.name} value={r.name}>{r.purpose}</option>)}</datalist>
      {row && row.choices.length > 0
        ? <select aria-label="new value" value={value} onChange={(ev) => setValue(ev.target.value)} style={{ ...box, flex: '1 1 160px', width: 'auto' }}>
            <option value="">choose…</option>{row.choices.map((c) => <option key={c} value={c}>{c}</option>)}</select>
        : <input aria-label="new value" type={secret ? 'password' : 'text'} autoComplete="new-password" value={value} spellCheck={false}
            placeholder={secret ? 'typed once, never shown again' : (row?.value ?? '')}
            onChange={(ev) => { setValue(ev.target.value); setRefused(null); }} style={{ ...box, flex: '1 1 160px', width: 'auto' }} />}
      <button type="button" className="tool-btn" disabled={busy || !name.trim() || value === ''} onClick={() => set()}>set</button>
      {row?.set && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="take out" onConfirm={unset} confirmAriaLabel="confirm take out"
        armedLabel={`take ${row.name} out?`} key={row.name} />}
    </div>
    {row && <div style={small}>{row.purpose ? `${row.purpose} · ` : ''}{row.set ? `set in ${row.source}` : 'not set'}
      {!row.secret && row.value ? ` (${row.value})` : ''} · {row.restart_required ? 'read when the hub starts' : 'read at once'}</div>}
    {done && <div role="status" style={{ ...small, color: 'var(--green)', marginTop: 4 }}>{done}</div>}
    {refused && <div role="alert" style={{ ...small, color: 'var(--red)', marginTop: 4 }}>
      {refused.text}
      {refused.closest && <> <button type="button" className="tool-btn" onClick={() => pick(refused.closest)}>use {refused.closest}</button></>}
      {refused.needs.length > 0 && <> <button type="button" className="tool-btn" disabled={busy}
        onClick={() => set(Object.fromEntries(refused.needs.map((n) => [n, true as const])))}>I understand, set it</button></>}
    </div>}
    {waiting.length > 0 && <div data-testid="pending-restart" style={{ ...small, color: 'var(--amber)', marginTop: 4 }}>
      restart the hub to apply: {waiting.join(', ')}</div>}
    <button type="button" className="tool-btn" style={{ marginTop: 6 }} title="after a change made in a terminal or an editor"
      onClick={rereadFiles}>reload files and keys</button>
    <div style={{ marginTop: 6 }}><DeviceSignIn /></div>
    <EffectiveView e={view.e} d={view.d} />
  </Card>;
}

function EffectiveView({ d, e }: { d: any; e: any }) {
  const now = d?.effective;
  if (!now) return e ? <div style={small}>the source map is not available · {e}</div> : null;
  const line = (key: string, children: React.ReactNode) => <div key={key} style={{ ...small, overflowWrap: 'anywhere' }}>{children}</div>;
  const head = (text: string) => <h4 style={{ ...noteS, color: 'var(--ink)', margin: '10px 0 2px' }}>{text}</h4>;
  const settings = arr(now, 'settings'), variables = arr(now, 'variables'), unread = arr(now, 'unread');
  return <section data-testid="effective-config" aria-label="What is in force">
    {head(`In force in profile ${now.profile}`)}
    {now.managed?.active && line('managed', `managed by your administrator: ${now.managed.writes}`)}
    <div style={{ maxHeight: 260, overflow: 'auto' }}>
      {settings.length + variables.length === 0 && line('none', 'everything is at its default')}
      {settings.map((s) => line(s.name, <><span style={mono}>{s.name} = {typeof s.value === 'string' ? s.value : JSON.stringify(s.value)}</span> · {s.supplied_by}
        {s.outranked_by ? ` · ${s.outranked_by} is set and wins` : ''}</>))}
      {variables.map((v) => line(v.name, <><span style={mono}>{v.name}{v.value ? ` = ${v.value}` : ''}</span> · {v.supplied_by}
        {arr(v, 'also_set_in').length ? ` · also in ${arr(v, 'also_set_in').join(', ')}` : ''}{v.wins_over ? ` · wins over ${v.wins_over}` : ''}
        {v.note ? ` · ${v.note}` : ''}</>))}
      {unread.length > 0 && <div style={{ ...small, color: 'var(--amber)' }}>in a .env file, but not names this build declares: {unread.join(', ')}</div>}
      {arr(now, 'unread_files').length > 0 && <div style={{ ...small, color: 'var(--amber)' }}>not looked into (a link, a pipe or unreadable), and can win over what is shown: {arr(now, 'unread_files').join(', ')}</div>}
      {head('Which file each agent is given')}
      {arr(now, 'files').map((f) => line(f.name, <>{f.name}: <span style={mono}>{f.in_use || 'none'}</span></>))}
      {head('When each file is read')}
      {arr(d.map, 'files').map((f) => line(f.id, <><b>{f.name}</b> · {f.read_when} · written by {f.written_by}</>))}
    </div>
    <a href={docHref('configuration')} target="_blank" rel="noopener noreferrer" style={small}>every source, where each secret lives, and which wins ↗</a>
  </section>;
}
