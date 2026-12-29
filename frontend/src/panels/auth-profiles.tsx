/* Provider keys (H033, H372) — every key pool the hub uses, and the changes to one.

   One card per provider with a key: how many are ready, which key rests, why, for how long and
   what the owner can do about it; how the pool picks the next key; add, remove and "use again
   now". A key is typed once, stored encrypted by the hub and never shown again, not even in
   part: a row is named by its label, its place and a one-way id. A key that is also set in
   `.env` or Integrations is removed from the pool only, and the panel says where it still is. */
import React, { useRef, useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { Card, State, Tag, asLive, inpS, mono, note, refusalReason, useApi } from '../panel-kit';
import { guardFlags, guardRefusal, type GuardFlags, type GuardRefusal } from '../selection-guard';

export const AUTH_PROFILES_PATH = '/api/llm/auth-profiles';

type PoolKey = { key_id: string; label: string; source: string; state: 'ready' | 'resting'; reason: string | null;
  last_status: number | null; retry_in_s: number; remedy: string };
type Pool = { provider?: string; display_name?: string; key_name?: string; strategy?: string; size?: number; healthy?: number;
  exhausted?: boolean; removed?: number; error?: string; in_use?: boolean; profiles?: PoolKey[] };
type Removed = { key_id: string; still_in: string };

const REASON: Record<string, string> = { billing: 'out of credit', rejected: 'rejected', forbidden: 'refused access',
  rate_limit: 'rate-limited', failed: 'a request failed' };
const PLACE: Record<string, string> = { added: 'added here', environment: '.env', integrations: 'Integrations',
  administrator: 'set by the administrator', external: 'your external secret source' };
const STRATEGY: Record<string, string> = {
  fill_first: 'one key until it is refused', round_robin: 'each new conversation takes the next key',
  least_used: 'the key with the fewest requests', random: 'any usable key',
};

/* What to add when the running hub did not take a change into its model router. */
const APPLIED: Record<string, string> = { restart: 'stored, but the model router could not reload: restart the hub to use it',
  'when used': 'no model of this provider answers now; whatever uses it next takes the change' };
const withApplied = (text: string, r: any) => (APPLIED[r?.applied] ? `${text} · ${APPLIED[r.applied]}` : text);

export function waitText(seconds: number): string {
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))} s`;
  const min = Math.ceil(seconds / 60);
  return min < 60 ? `${min} min` : `${Math.floor(min / 60)} h ${min % 60} min`;
}
const why = (err: any) => (err?.body?.detail && String(err.body.detail)) || refusalReason(err, String(err?.status || 'error'));

function summary(p: Pool): [string, string] {
  if (p.error) return ['cannot be read', 'var(--red)'];
  const size = p.size ?? p.profiles?.length ?? 0;
  if (!size) return [p.removed ? `no key · ${p.removed} removed` : 'no key', 'var(--ink-2)'];
  const resting = size - (p.healthy ?? size);
  if (!resting) return [`${size} ${size === 1 ? 'key' : 'keys'} ready`, 'var(--green)'];
  return resting === size ? ['every key rests', 'var(--red)'] : [`${resting} of ${size} keys resting`, 'var(--amber)'];
}

function PoolCard({ id, pool, strategies, busy, run }: {
  id: string; pool: Pool; strategies: string[]; busy: boolean; run: (p: () => Promise<any>, done: string) => void;
}) {
  const [asked, setAsked] = useState<string | null>(null);   // the key id (or 'all') whose removal waits for a yes
  const [text, colour] = summary(pool);
  const name = pool.display_name || id;
  const base = `${AUTH_PROFILES_PATH}/${encodeURIComponent(id)}`;
  const keys = pool.profiles || [];
  const confirm = (what: string, path: string, done: string) => (
    <span role="alertdialog" aria-label={`remove ${what}`} style={{ display: 'inline-flex', gap: 5, alignItems: 'center' }}>
      <span>Remove {what}? The hub keeps no copy.</span>
      <button className="tool-btn" disabled={busy} onClick={() => { setAsked(null); run(() => apiDelete(path, { admin: true }), done); }}>Remove</button>
      <button className="tool-btn" onClick={() => setAsked(null)}>Cancel</button>
    </span>);
  return <li aria-label={name} style={{ listStyle: 'none', padding: '8px 0', borderTop: '1px solid var(--n-rule-field)' }}>
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      <span style={note}>{name}</span>{name !== id && <span style={mono}>{id}</span>}
      <Tag c={colour}>{text}</Tag>
      {pool.in_use && <Tag c="var(--ink-2)">in use</Tag>}
      {keys.length > 0 && pool.strategy && <label style={{ ...note, marginLeft: 'auto' }}>next key{' '}
        <select aria-label={`how ${name} picks a key`} style={inpS} value={pool.strategy} disabled={busy}
          onChange={(ev) => { const strategy = ev.target.value; run(() => apiPut(`${base}/strategy`, { strategy }, { admin: true }), `${name}: ${STRATEGY[strategy] || strategy}`); }}>
          {strategies.map((s) => <option key={s} value={s}>{STRATEGY[s] || s}</option>)}
        </select></label>}
    </div>
    {pool.error && <div role="alert" style={{ ...note, color: 'var(--red)' }}>{pool.error}</div>}
    <ul style={{ margin: '4px 0 0', padding: 0 }}>
      {keys.map((k) => {
        const label = k.label || `key ${k.key_id}`;
        return <li key={k.key_id} aria-label={label} style={{ listStyle: 'none', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', padding: '3px 0' }}>
          <span style={note}>{k.label || 'key'}</span><span style={mono}>{k.key_id}</span>
          <span style={{ ...note, color: 'var(--ink-2)' }}>{PLACE[k.source] || k.source}</span>
          {k.state === 'resting'
            ? <Tag c="var(--amber)">{REASON[k.reason || ''] || 'resting'} · {waitText(k.retry_in_s)}</Tag>
            : <Tag c="var(--green)">ready</Tag>}
          {k.state === 'resting' && <button className="tool-btn" disabled={busy} aria-label={`use ${label} again now`}
            onClick={() => run(() => apiPost(`${base}/reset`, { key_id: k.key_id }, { admin: true }), `${label} is used again now`)}>use again now</button>}
          {k.source !== 'administrator' && (asked === k.key_id
            ? confirm(label, `${base}/keys/${k.key_id}`, `${label} removed`)
            : <button className="tool-btn" disabled={busy} aria-label={`remove ${label}`} onClick={() => setAsked(k.key_id)}>remove</button>)}
          {k.remedy && <div style={{ ...note, color: 'var(--ink-2)', flexBasis: '100%' }}>{k.remedy}</div>}
        </li>;
      })}
    </ul>
    {keys.length > 1 && !keys.some((k) => k.source === 'administrator') && (asked === 'all'
      ? confirm(`every ${name} key`, base, `${name}: every key removed`)
      : <button className="tool-btn" disabled={busy} aria-label={`log ${name} out`} onClick={() => setAsked('all')}>log out</button>)}
  </li>;
}

export function AuthProfilesPanel() {
  const { d, e, loading, reload } = useApi(AUTH_PROFILES_PATH, true, true) as any;
  const pools: [string, Pool][] = Object.entries((d?.pools || {}) as Record<string, Pool>);
  const shown = pools.filter(([, p]) => p.size === undefined || p.size > 0 || p.removed || p.error);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const [provider, setProvider] = useState('');
  const [value, setValue] = useState('');
  const [label, setLabel] = useState('');
  const [guard, setGuard] = useState<GuardRefusal | null>(null);
  // The key while the consent card is open: never rendered, dropped on cancel or once sent.
  const pending = useRef('');

  const run = (send: () => Promise<any>, done: string) => {
    setBusy(true); setMsg(null);
    send().then((r) => {
      const left = [...new Set(((r?.removed || []) as Removed[]).map((x) => x.still_in).filter(Boolean))].map((s) => PLACE[s] || s);
      const text = left.length ? `${done} · still set in ${left.join(', ')}: this provider no longer uses it, delete it there too` : done;
      setMsg({ text: withApplied(text, r) });
    }).catch((err) => setMsg({ text: `not done · ${why(err)}`, bad: true }))
      .finally(() => { setBusy(false); reload(); });
  };
  const forget = () => { pending.current = ''; setGuard(null); };
  const add = (flags: GuardFlags = {}) => {
    const key = value.trim() || pending.current;
    if (!key || !provider) return;
    pending.current = key; setValue(''); setBusy(true); setMsg(null);
    apiPost(`${AUTH_PROFILES_PATH}/${encodeURIComponent(provider)}/keys`,
      { value: key, label: label.trim(), ...(flags.acknowledge_training ? { acknowledge_training: true } : {}) },
      { admin: true, accept: (status, body: any) => status === 409 && body?.error === 'selection_guard' })
      .then((r: any) => {
        const refusal = guardRefusal({ status: r?.error === 'selection_guard' ? 409 : 200, body: r });
        if (refusal) { setGuard(refusal); return; }
        forget(); setLabel('');
        setMsg({ text: withApplied(r?.added === false ? 'the pool already has this key' : 'key added; it is never shown again', r) });
        reload();
      })
      .catch((err) => { forget(); setMsg({ text: `not done · ${why(err)}`, bad: true }); })
      .finally(() => setBusy(false));
  };

  return <Card title="CLOUD AUTH PROFILES" live={asLive(d)} sub={shown.length} onReload={reload}>
    <State e={e} loading={loading} n={shown.length} />
    <ul aria-label="provider key pools" style={{ margin: 0, padding: 0 }}>
      {shown.map(([id, p]) => <PoolCard key={id} id={id} pool={p} strategies={d?.strategies || []} busy={busy} run={run} />)}
    </ul>
    {pools.length > 0 && <form onSubmit={(ev) => { ev.preventDefault(); add(); }} style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 8 }}>
      <select aria-label="provider" style={inpS} value={provider} onChange={(ev) => { setProvider(ev.target.value); forget(); }}>
        <option value="">add a key to…</option>
        {pools.map(([id, p]) => <option key={id} value={id}>{p.display_name || id} · {id}</option>)}
      </select>
      <input aria-label="API key" type="password" autoComplete="off" placeholder="API key" style={inpS} value={value} onChange={(ev) => setValue(ev.target.value)} />
      <input aria-label="label" placeholder="label (optional)" maxLength={64} style={inpS} value={label} onChange={(ev) => setLabel(ev.target.value)} />
      <button className="tool-btn" type="submit" disabled={busy || !provider || !value.trim()}>add key</button>
    </form>}
    {guard && <div role="alertdialog" aria-label="before this key is used" style={{ ...note, marginTop: 8, padding: 8, border: '1px solid var(--amber)', borderRadius: 4 }}>
      {guard.guards.map((g, i) => <div key={i}>{g.message}</div>)}
      <div style={{ color: 'var(--ink-2)', margin: '4px 0' }}>Your acknowledgement is written to the audit log.</div>
      <button className="tool-btn" disabled={busy} onClick={() => add(guardFlags(guard))}>I understand, add the key</button>{' '}
      <button className="tool-btn" onClick={forget}>Cancel</button>
    </div>}
    {msg && <div role="status" style={{ ...note, color: msg.bad ? 'var(--red)' : 'var(--ink-2)', marginTop: 6 }}>{msg.text}</div>}
    <div style={{ ...note, color: 'var(--ink-2)', marginTop: 6 }}>a key a provider refuses rests and the next one is used · keys are never shown</div>
  </Card>;
}
