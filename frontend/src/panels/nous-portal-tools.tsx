/* H041 — the hosted tools of the owner's Nous Portal account and the proxy for his own programs. Each is off until he
   read its own text here and agreed; the hub says who does each tool now (agents/core/llm/nous_gateway.py). */
import React, { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { mono, refusalReason } from '../panel-kit';

const small = { fontSize: 'var(--n-fs-meta)' } as const;
type Part = { on: boolean; terms: string[]; revision: string; terms_changed: boolean; why: string; calls: number };
type Tool = Partial<Part> & { id: string; title: string; partner: string; offered: boolean; state: 'portal' | 'direct' | 'not_offered'; uses: string };
type Proxy = Part & { path: string; api_on: boolean; owner_keys: number };
type Hosted = { page: string; tools: Tool[]; proxy: Proxy; note?: string };

const plan = (page: string) => /^(https:\/\/|http:\/\/(127\.0\.0\.1|localhost)[:/])/.test(page) ? page : null;

export function NousPortalTools({ onChanged }: { onChanged?: () => void } = {}) {
  const [state, setState] = useState<Hosted | null>(null);
  const [reading, setReading] = useState('');       // whose text is open
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const why = (err: any) => `Not done: ${err?.body?.error || refusalReason(err, 'the hub did not answer')}`;
  const load = () => apiGet<Hosted>('/api/admin/nous-portal/tools', { admin: true }).then(setState).catch((err) => setMsg(why(err)));
  useEffect(() => { void load();
  // The first read belongs to this mount.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const turn = async (id: string, on: boolean, revision = '') => {
    setBusy(true); setMsg('');
    const body = on ? { on, revision } : { on };
    try {
      const next = id === 'proxy' ? await apiPost<Hosted>('/api/admin/nous-portal/proxy', body, { admin: true })
        : await apiPost<Hosted>(`/api/admin/nous-portal/tools/${id}`, body, { admin: true });
      setState(next); setReading(''); setMsg(next.note || ''); onChanged?.();
    } catch (err) { setMsg(why(err)); void load(); } finally { setBusy(false); }
  };
  const line = (id: string, title: string, part: Partial<Part>, now: React.ReactNode) => (
    <li key={id} aria-label={title} style={{ padding: '3px 0' }}>
      <strong>{title}</strong>: {now}{' '}
      {part.on ? <button className="tool-btn" disabled={busy} aria-label={`turn off ${title}`} onClick={() => void turn(id, false)}>turn off</button>
        : part.terms?.length ? <button className="tool-btn" aria-expanded={reading === id} aria-label={`turn on ${title}`} disabled={busy}
          onClick={() => setReading(reading === id ? '' : id)}>{reading === id ? 'not now' : 'turn on…'}</button> : null}
      {part.terms_changed && <> <button className="tool-btn" aria-expanded={reading === id} disabled={busy}
        onClick={() => setReading(reading === id ? '' : id)}>read what changed</button></>}
      {part.why && <div role="status">Refused now: {part.why}</div>}
      {reading === id && <section aria-label={`what ${title} means`}>
        <ul style={{ margin: '4px 0 6px 18px', padding: 0 }}>{(part.terms || []).map((text, i) => <li key={i}>{text}</li>)}</ul>
        <button className="tool-btn" disabled={busy} onClick={() => void turn(id, true, part.revision)}>I agree, turn it on</button>
      </section>}
    </li>);

  if (!state) return msg ? <p role="status" style={small}>{msg}</p> : null;
  const page = plan(state.page), proxy = state.proxy;
  return <section aria-label="Nous Portal tools and programs">
    <ul style={{ ...small, listStyle: 'none', margin: '6px 0', padding: 0 }}>
      {state.tools.filter((tool) => tool.offered).map((tool) => line(tool.id, tool.title, tool, tool.state === 'portal'
        ? <>through Nous Portal and {tool.partner}{tool.calls ? `, ${tool.calls} so far` : ''}</>
        : <>not through the portal; done by {tool.uses}{tool.on ? ' (another search service was chosen since)' : ''}</>))}
      {line('proxy', 'Programs on this computer', proxy, proxy.on ? <>can ask the account’s model at{' '}
        <span style={mono}>{window.location.origin}{proxy.path}</span>{!proxy.api_on ? '. First turn on the OpenAI-compatible API in Settings'
          : !proxy.owner_keys ? '. First issue a key of your own for the OpenAI-compatible API' : ', with one of your own keys'}.</>
        : 'cannot use the account.')}
    </ul>
    <p style={small}>Nerva does not send these there: {state.tools.filter((tool) => !tool.offered).map((tool) => tool.title).join(', ')}.{' '}
      {page && <a href={page} target="_blank" rel="noopener noreferrer">open your Nous plan</a>}</p>
    {msg && <div role="status" style={small}>{msg}</div>}
  </section>;
}
