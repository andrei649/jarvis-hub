/* H385 — the owner's Nous Portal account as a chat model, one step at a time: read and allow, sign in, choose a
   model, try it, use it, withdraw. The hub knows the step (agents/core/routers/nous_portal.py), so a page that was
   closed goes on where it stopped. Nothing is asked of the portal before the owner agreed to the text shown here,
   and no key or token passes through the page. H041: below it, the portal's web tools and the proxy for programs on
   this computer (nous-portal-tools.tsx), each with a text and a question of its own. */
import React, { useEffect, useRef, useState } from 'react';
import { counted } from '../romanian/words';
import { apiGet, apiPost } from '../api/client';
import { showDateTime } from '../clock';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Tag, inpS, mono, refusalReason } from '../panel-kit';
import { NousPortalTools } from './nous-portal-tools';
import { guardFlags, guardRefusal, SelectionGuardConfirm, type GuardRefusal } from '../selection-guard';

const small = { fontSize: 'var(--n-fs-meta)' } as const;
const quiet = { ...small, color: 'var(--ink-2)' } as const;
export const PORTAL_WORDS = 'nous portal chat model account web search page reading tools proxy programs';

type Model = { id: string; name: string; context: number | null; input: number | null; output: number | null; cached: number | null };
type Places = { conversations: string[]; next_messages: string[]; channels: string[]; agents: string[]; fallback: boolean; pictures: boolean;
  tools?: string[]; proxy?: boolean };
type Status = { step: 'allow' | 'sign_in' | 'model' | 'try' | 'use'; terms: string[]; revision: string; allowed: boolean;
  terms_changed: boolean; client_id: boolean; sign_in: 'ok' | 'none' | 'ended'; model: Model | null; held: string; blocked: string;
  tried: { answer: string; cost_usd?: number | null } | null; places: Places; choose_with: string | null; tools: string;
  renewal: { failures: number; stopped: boolean } | null };
type Login = { login_id: string; user_code: string; verification_uri?: string; verification_uri_complete?: string; interval?: number };
type Used = { id: string; at: number; session: string; title: string; agent: string; purpose: string; model: string; state: string;
  input_tokens: number; output_tokens: number; cache_read_tokens: number; cost_usd: number | null; set_aside_usd: number | null };
type Usage = { tool_requests?: Record<string, number>; total: number; older: number; days: number; cost_usd: number; requests: Used[] };
type Ended = { portal: string; conversations: Array<{ session: string; title: string; now: string }>; channels: string[];
  agents: string[]; fallback: boolean; still_named: string[]; tools?: string[]; proxy?: boolean };

const usd = (value: number | null | undefined) => value == null ? 'cost unknown' : `$${value.toFixed(6)}`;
const price = (m: Model) => m.input == null ? 'no price in the portal’s list' : !m.input && !m.output ? 'free'
  : `$${m.input} in, $${m.output} out per million tokens`;
const size = (m: Model) => m.context ? `reads ${m.context.toLocaleString('en-US')} tokens` : 'size unknown';

function link(value: unknown): string | null {
  try {
    const url = new URL(String(value));
    const here = url.hostname === '127.0.0.1' || url.hostname === 'localhost';
    return (url.protocol === 'https:' || (url.protocol === 'http:' && here)) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function usedIn(p: Places): string {
  return [p.conversations.length ? counted(p.conversations.length, 'conversation') : '', p.next_messages.length ? counted(p.next_messages.length, 'next message') : '',
    p.channels.length ? `channels: ${p.channels.join(', ')}` : '', p.agents.length ? `agents: ${p.agents.join(', ')}` : '',
    p.fallback ? 'the fallback list' : '', p.pictures ? 'pictures' : '',
    p.tools?.length ? `web tools: ${p.tools.join(', ')}` : '', p.proxy ? 'programs on this computer' : ''].filter(Boolean).join(' · ') || 'nothing yet';
}

function UsageTable({ usage, more }: { usage: Usage; more: React.ReactNode }) {
  const tools = Object.entries(usage.tool_requests || {}).filter(([, count]) => count > 0);
  const asked = tools.length > 0 && <p style={small}>Web tools are not in this list, because only the portal knows their cost.
    Requests since each was turned on: {tools.map(([name, count]) => `${name} ${count}`).join(', ')}.</p>;
  if (!usage.total) return <>{asked}<p style={small}>No model request used the account in the last {usage.days} days.</p></>;
  return <>
    {asked}
    <p style={small}>The last {usage.days} days: {usage.total} {usage.total === 1 ? 'request' : 'requests'}, {usd(usage.cost_usd)}</p>
    <div style={{ overflowX: 'auto' }}><table aria-label="what used Nous Portal" style={{ width: '100%', textAlign: 'left', ...small }}>
      <thead><tr><th>When</th><th>For what</th><th>Agent</th><th>Conversation</th><th>Model</th><th>Tokens in / out</th><th>Cost</th></tr></thead>
      <tbody>{usage.requests.map((r) => <tr key={r.id}>
        <td>{showDateTime(r.at * 1000)}</td><td>{r.purpose || 'not recorded'}</td><td>{r.agent || '-'}</td>
        <td>{r.title || r.session || '-'}</td><td style={mono}>{r.model}</td>
        <td>{r.input_tokens} / {r.output_tokens}{r.cache_read_tokens ? ` · ${r.cache_read_tokens} from the cache` : ''}</td>
        <td>{r.state === 'refused' ? 'refused' : r.state === 'open' ? `not confirmed, up to ${usd(r.set_aside_usd)}` : usd(r.cost_usd)}</td>
      </tr>)}</tbody>
    </table></div>
    {usage.older > 0 && <><p style={quiet}>and {usage.older} older</p>{more}</>}
  </>;
}

export function NousPortal({ onChanged }: { onChanged?: () => void } = {}) {
  const [state, setState] = useState<Status | null>(null);
  const [damaged, setDamaged] = useState(false);
  const [login, setLogin] = useState<Login | null>(null);
  const [models, setModels] = useState<Model[] | null>(null);
  const [find, setFind] = useState('');
  const [asked, setAsked] = useState<{ id: string; refusal: GuardRefusal } | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [ended, setEnded] = useState<Ended | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState('');
  const timer = useRef<number | undefined>(undefined);
  const waiting = useRef(0);          // an answer for an older sign-in, or after the page closed, starts nothing
  const stop = () => { waiting.current += 1; window.clearTimeout(timer.current); };

  const why = (err: any) => `Not done: ${err?.body?.error || refusalReason(err, 'the hub did not answer')}`;
  const load = () => apiGet<Status>('/api/admin/nous-portal', { admin: true })
    .then((next) => { setDamaged(false); setState(next); })
    .catch((err) => { setDamaged(err?.body?.reason === 'unreadable'); setMsg(why(err)); });
  useEffect(() => { void load(); return stop;
  // The first read belongs to this mount.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** One request at a time; its answer or its refusal is said here. */
  const run = async <T,>(name: string, call: () => Promise<T>, then: (answer: T) => void) => {
    setBusy(name); setMsg('');
    try { then(await call()); } catch (err) { setMsg(why(err)); } finally { setBusy(''); }
  };
  const take = (next: Status) => { setState(next); onChanged?.(); };

  const allow = () => run('allow', () => apiPost<Status>('/api/admin/nous-portal/allow', { revision: state!.revision }, { admin: true }),
    (next) => { setEnded(null); take(next); });
  const poll = (current: Login, wait: number, mine: number) => {
    timer.current = window.setTimeout(() => {
      apiPost<any>('/api/admin/nous-portal/poll', { login_id: current.login_id }, { admin: true })
        .then((r) => {
          if (mine !== waiting.current) return;
          if (r?.state === 'pending') poll(current, Math.min(60, Math.max(1, Number(r.retry_after) || 5)), mine);
          else { setLogin(null); setMsg(r?.state === 'complete' ? 'Signed in.' : 'The code expired. Sign in again.'); void load(); }
        })
        .catch((err) => { if (mine === waiting.current) { setLogin(null); setMsg(why(err)); } });
    }, wait * 1000);
  };
  const signIn = () => {
    stop();
    const mine = waiting.current;
    void run('login', () => apiPost<Login>('/api/admin/nous-portal/login', {}, { admin: true }),
      (r) => { if (mine === waiting.current) { setLogin(r); poll(r, Math.max(1, Number(r.interval) || 5), mine); } });
  };
  const list = () => run('models', () => apiGet<{ models: Model[] }>('/api/admin/nous-portal/models', { admin: true }), (r) => setModels(r.models));
  const choose = async (id: string, flags = {}) => {
    setBusy('model'); setMsg(''); setAsked(null);
    try {
      const next = await apiPost<Status & { note?: string }>('/api/admin/nous-portal/model', { model: id, ...flags }, { admin: true });
      setModels(null); take(next); setMsg(next.note || '');
    } catch (err) {
      const refusal = guardRefusal(err);
      if (refusal) setAsked({ id, refusal }); else setMsg(why(err));
    } finally { setBusy(''); }
  };
  const tryIt = () => run('try', () => apiPost<any>('/api/admin/nous-portal/try', {}, { admin: true }),
    (r) => { setMsg(`It answered “${r.answer}” · ${r.input_tokens ?? '?'} tokens in, ${r.output_tokens ?? '?'} out, ${usd(r.cost_usd)}`); void load(); });
  const fallback = (on: boolean) => run('fallback', () => apiPost<Status>('/api/admin/nous-portal/fallback', { on }, { admin: true }), take);
  const showUsage = () => usage ? setUsage(null)
    : void run('usage', () => apiGet<Usage>('/api/admin/nous-portal/usage', { admin: true }), setUsage);
  const showOlder = (from: Usage) => run('older', () => apiGet<Usage>(
    `/api/admin/nous-portal/usage?before=${encodeURIComponent(from.requests[from.requests.length - 1].id)}`, { admin: true }),
    (next) => setUsage((now) => now === from ? { ...next, requests: [...from.requests, ...next.requests] } : now));
  const withdraw = () => run('withdraw', () => apiPost<Ended>('/api/admin/nous-portal/withdraw', {}, { admin: true }),
    (r) => { stop(); setLogin(null); setModels(null); setUsage(null); setAsked(null); setEnded(r); void load(); onChanged?.(); });

  const s = state;
  const url = login && link(login.verification_uri_complete || login.verification_uri);
  const shown = (models || []).filter((m) => `${m.id} ${m.name}`.toLowerCase().includes(find.trim().toLowerCase()));
  const stopped = s && (s.held || (s.step === 'use' || s.step === 'try' ? s.blocked : ''));
  const button = (name: string, label: string, act: () => void) => (
    <button className="tool-btn" disabled={!!busy} onClick={act}>{busy === name ? 'please wait…' : label}</button>);
  return (
    <li aria-label="Nous Portal for chat" style={{ borderBottom: '1px solid var(--panel-line)', padding: '7px 0' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', ...small }}>
        <strong>Nous Portal for chat</strong><Tag>account</Tag>
        {s && <Tag c={s.sign_in === 'ended' || s.terms_changed ? 'var(--amber)' : s.step === 'use' ? 'var(--green)' : 'var(--ink-2)'}>
          {s.terms_changed ? 'read it again' : !s.allowed ? 'not allowed' : s.sign_in === 'ended' ? 'sign in again' : s.step === 'use' ? 'ready' : 'not finished'}</Tag>}
        {s?.model && <span style={mono}>{s.model.id}</span>}
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'hide' : s?.allowed ? 'details' : 'set up'}</button>
          {(s?.allowed || s?.terms_changed || damaged) && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="withdraw" armedLabel="yes, withdraw" busy={busy === 'withdraw'}
            prompt="Deletes the sign-in and takes the account out of every place." onConfirm={withdraw} />}
        </span>
      </div>
      {s?.sign_in === 'ended' && s.allowed && <div role="alert" style={{ ...small, marginTop: 4 }}>
        The portal does not accept the stored sign-in any more. {button('login', 'sign in again', signIn)}</div>}
      {!!s?.renewal?.failures && <div role="status" style={{ ...small, marginTop: 4 }}>
        The portal could not be reached to renew the sign-in ({s.renewal.failures}). {s.renewal.stopped
          ? 'Nerva stopped trying; the next message that uses it tries again.' : 'Nerva tries again by itself.'}</div>}
      {login && <div style={{ ...small, marginTop: 4 }}>
        Enter the code <span style={mono}>{login.user_code}</span> on the Nous page. This line changes by itself when you are done.{' '}
        {url && <a href={url} target="_blank" rel="noopener noreferrer">open the Nous page</a>}{' '}
        <button className="tool-btn" onClick={() => { stop(); setLogin(null); }}>stop waiting</button></div>}
      {open && s && <div style={{ marginTop: 6 }}>
        {!s.allowed && <section aria-label="what it means">
          {s.terms_changed && <p style={small}>This text has changed since you agreed. The account is not used until you agree again.</p>}
          <ul style={{ ...small, margin: '0 0 6px 18px', padding: 0 }}>{s.terms.map((line, i) => <li key={i}>{line}</li>)}</ul>
          {s.held ? <p style={small}>Not possible now: {s.held}.</p> : button('allow', 'I agree, allow it', () => void allow())}
        </section>}
        {s.allowed && s.sign_in === 'none' && !login && <p style={small}>{s.client_id ? button('login', 'sign in to Nous', signIn)
          : 'First enter the app’s client id on the Nous Portal line below.'}</p>}
        {s.allowed && s.sign_in === 'ok' && <>
          <p style={small}>{s.model ? <>Model <span style={mono}>{s.model.id}</span> · {size(s.model)} · {price(s.model)} </> : 'Choose a model of the account’s own list. '}
            {models ? <button className="tool-btn" onClick={() => setModels(null)}>hide the list</button>
              : button('models', s.model ? 'choose another' : 'show the models', () => void list())}{' '}
            {s.model && button('try', 'send a test message', () => void tryIt())}</p>
          {models && <div>
            <label htmlFor="nous-portal-find" style={small}>Find a model</label>{' '}
            <input id="nous-portal-find" value={find} onChange={(ev) => setFind(ev.target.value)} style={{ ...inpS, minWidth: 140 }} />
            <ul aria-label="models of the account" style={{ ...small, maxHeight: 260, overflowY: 'auto', margin: '6px 0', padding: 0, listStyle: 'none' }}>
              {shown.map((m) => <li key={m.id} style={{ padding: '3px 0' }}><span style={mono}>{m.id}</span> · {size(m)} · {price(m)}{' '}
                <button className="tool-btn" disabled={!!busy} aria-label={`use ${m.id}`} onClick={() => void choose(m.id)}>use</button></li>)}
              {!shown.length && <li>nothing matches</li>}
            </ul></div>}
          {asked && <SelectionGuardConfirm refusal={asked.refusal} onCancel={() => setAsked(null)}
            onConfirm={() => choose(asked.id, guardFlags(asked.refusal))} />}
          {s.model && <>
            {stopped ? <p role="status" style={small}>Not used now: {stopped}.</p> : null}
            <p style={small}>It answers only where you choose it: beside the message box, for one agent or channel, or with{' '}
              <span style={mono}>{s.choose_with}</span> in a conversation. Used in: {usedIn(s.places)}.</p>
            <label style={small}><input type="checkbox" checked={s.places.fallback} disabled={!!busy}
              onChange={(ev) => void fallback(ev.target.checked)} /> also ask it, last, when the model that should answer fails</label>
          </>}
        </>}
        <p style={quiet}>{s.tools}</p>
        {((s.allowed && s.sign_in === 'ok') || !!s.places.tools?.length || s.places.proxy) && <NousPortalTools onChanged={() => { void load(); onChanged?.(); }} />}
        <button className="tool-btn" aria-expanded={!!usage} disabled={!!busy} onClick={showUsage}>{usage ? 'hide what used it' : 'what used it'}</button>
        {usage && <UsageTable usage={usage} more={button('older', 'show older', () => void showOlder(usage))} />}
      </div>}
      {ended && <div role="status" style={{ ...small, marginTop: 6 }}>
        Withdrawn. At the portal: {ended.portal}
        <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
          {ended.conversations.map((c) => <li key={c.session}>{c.title || c.session}: answered by {c.now} from now on</li>)}
          {[...ended.channels, ...ended.agents].map((name) => <li key={name}>{name}: no model of its own any more</li>)}
          {ended.fallback && <li>taken out of the fallback list</li>}
          {(ended.tools || []).map((name) => <li key={name}>{name}: not through the portal any more</li>)}
          {ended.proxy && <li>programs on this computer cannot use it any more</li>}
          {ended.still_named.map((line) => <li key={line}>still names it, and is refused: {line}</li>)}
        </ul></div>}
      {msg && <div role="status" style={{ ...small, marginTop: 4 }}>{msg}</div>}
    </li>
  );
}
