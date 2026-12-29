/* MCP servers — the owner's servers, the reviewed catalog, install and sign-in (G9).

   - Servers (`GET /api/admin/mcp`): each one's origin, scopes, account, health, price and revocation
     (./mcp-facts), its transport and agreed MCP version, how it signs in, which of its
     secrets are set (names only), what keeps it down (a sign-in, a settings or an outage
     problem), add / test / edit / connect / refresh tools / log / revoke / remove (the
     forms are in ./mcp-manage), and for an HTTP server the
     OAuth sign-in (`…/{name}/oauth/start`, `DELETE …/{name}/oauth`).
   - Catalog (`GET /api/admin/mcp/catalog?q=`): the Hermes manifests Nerva vendored as data
     and re-checks against MANIFEST.json, with a search.
   - Install card (`POST …/catalog/preview`, then `…/catalog/reviews`): it shows exactly what
     will run — the command line or the HTTPS endpoint, the environment, the secret names —
     and the hub starts it only after the owner ticks "I have read what will run". The check
     carries the plan's digest, so the hub starts what was shown or refuses.
   - Tool review (`…/reviews/{id}/probe|install`, `DELETE …/reviews/{id}`): what the started
     server offers, what the scan refuses and what each tool costs in the prompt; a sign-in
     first where the server needs it. The hub keeps nothing until "Install", which saves the
     server with exactly the ticked tools, or nothing when anything fails (H548, H549).
   - "add a server" (`…/reviews`) opens the same review for a server the owner types, and
     "choose tools…" (`…/{name}/review`) for an installed one.
   - Deep link: `/v2/console/mcp?install=<catalog name>` (or `?link=<name>&config=<base64>`
     for a vendor's server, at most 32 KB) opens the install card. It is inert: it only fills
     the card the owner then reads and confirms.
   - Other programs that ask this hub (./mcp-inbound, H651): the switch, the agents they may
     ask, and a token for each.
   - Client tokens (`GET /api/mcp/tokens`): the tokens this hub issued to MCP clients that
     connect to it, each with a revoke button, and revoke all (H618).
   - Sign-in: the browser opens the server's sign-in page and returns to the hub's callback.
     When the browser cannot reach the hub's address, the owner pastes the address the
     browser ended on; the panel relays its code and state with the start's binding (H692).
*/
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api/client';
/* The kit's words style is imported as noteS: McpPanel's status line is a `note` state. */
import { Card, Tag, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';
import { ServerFacts } from './mcp-facts';
import { McpInbound } from './mcp-inbound';
import { FailureNote, Output, RevokeCard, ServerForm, ServerLog, endReview, said, useLook, type Failure, type Review } from './mcp-manage';
import { showDateTime } from '../clock';

export const MCP_PATH = '/api/admin/mcp';
export const CATALOG_PATH = '/api/admin/mcp/catalog';
export const TOKENS_PATH = '/api/mcp/tokens';

type Plan = {
  name: string; origin: 'catalog' | 'link'; catalog_name: string | null; commit: string | null;
  transport: string; command: string | null; url: string | null; host: string | null;
  env: Record<string, string>; inputs: { name: string; prompt: string; required: boolean; default: string; value: string }[];
  secrets: { name: string; prompt: string; required: boolean; has_default: boolean }[]; needs: string[];
  auth: string; trust: string; tools_allow: string[] | null; tools_deny: string[] | null;
  post_install: string; will_run: string; starts: string; digest: string; name_taken?: boolean;
  http_client_enabled?: boolean;
};
type Request = { name: string; link_config?: string };

const fail = (err: any) => refusalReason(err, String(err?.status || 'error'));

/* H556 — a server that is down on purpose starts at its next use, unless its tool list ran
   out; one that is failing (FailureNote says why) is tried again by itself. Null when there
   is nothing to add. */
export function connectionNote(s: any): string | null {
  const h = s?.health;
  if (!h || s.connected || h.connected) return null;
  if (h.state === 'connecting') return 'starting…';
  if ((h.state === 'lazy' || h.state === 'recycled') && s.tool_list?.expires_in_s <= 0) {
    return 'not running · its tool list ran out, so its tools are not offered until Nerva starts it to read them again';
  }
  if (h.state === 'lazy') return 'not started · its tools are from the last run; the first use starts it';
  if (h.state === 'recycled') return 'stopped while unused · the next use starts it';
  if (h.state === 'refused') return 'not tried again until you connect it';
  return h.last_error && typeof h.next_retry_in_s === 'number' ? `next try in ${Math.ceil(h.next_retry_in_s)} s` : null;
}

/** The deep link's request, read once from the address: `?install=` or `?link=&config=`. */
export function deepLinkRequest(search: string): Request | null {
  const q = new URLSearchParams(search);
  const install = q.get('install');
  if (install && /^[A-Za-z0-9_-]{1,64}$/.test(install)) return { name: install };
  const link = q.get('link'); const config = q.get('config');
  if (link && config && /^[A-Za-z0-9_-]{1,64}$/.test(link) && config.length <= 32 * 1024) return { name: link, link_config: config };
  return null;
}

/** Starting a server, or reaching a remote one, can take the hub a while. */
const LOOK = { admin: true, timeoutMs: 660_000 };

/** What a started server offers, and the choice the hub installs. Nothing of it is saved before.
    `confirmed` is the catalog request with the digest of the plan the owner read. */
export function ReviewCard({ first, confirmed, onDone, onCancel }: { first: Review; confirmed?: Request & { confirm: string }; onDone: (msg: string) => void; onCancel: () => void }) {
  const [review, setReview] = useState(first);
  const start = (r: Review) => new Set(r.tools.filter((t) => t.suggested).map((t) => t.name));
  const [chosen, setChosen] = useState<Set<string>>(() => start(first));
  const [busy, setBusy] = useState<'' | 'look' | 'install'>('');
  const [msg, setMsg] = useState<string | null>(null);
  /* Without this card nobody can go on with the review: it ends with it, except under an install the owner asked for. */
  const card = useRef({ gone: false, installing: false });
  useEffect(() => {
    const now = card.current; now.gone = false;
    return () => { now.gone = true; if (!now.installing) endReview(first.id); };
  }, [first.id]);
  const show = (r: Review) => { setReview(r); setChosen(start(r)); };
  const look = (trust?: string) => {
    setBusy('look'); setMsg(null);
    apiPost(`/api/admin/mcp/reviews/${encodeURIComponent(review.id)}/probe`, trust ? { trust } : {}, LOOK)
      .then((r: any) => show(r.review))
      .catch((err: any) => setMsg(`not checked · ${fail(err)}`))
      .finally(() => setBusy(''));
  };
  const install = () => {
    setBusy('install'); setMsg(null); card.current.installing = true;
    const choice = { listing: review.listing, tools: review.tools.filter((t) => chosen.has(t.name)).map((t) => t.name), trust: review.trust };
    (confirmed ? apiPost('/api/admin/mcp/catalog/install', { ...confirmed, ...choice, review: review.id }, LOOK)
      : apiPost(`/api/admin/mcp/reviews/${encodeURIComponent(review.id)}/install`, choice, LOOK))
      .then((r: any) => onDone(String(r?.message || 'installed')))
      .catch((err: any) => {
        card.current.installing = false;
        if (card.current.gone) endReview(review.id);
        if (err?.body?.error === 'tools_changed' && err.body.review) { show(err.body.review); setMsg('the server changed its tools since you saw them; nothing was saved, choose again'); }
        else setMsg(`nothing was saved · ${fail(err)}`);
      })
      .finally(() => setBusy(''));
  };
  const toggle = (name: string) => setChosen((now) => { const next = new Set(now); if (!next.delete(name)) next.add(name); return next; });
  const tokens = review.tools.filter((t) => chosen.has(t.name)).reduce((sum, t) => sum + t.prompt_tokens, 0);
  const again = review.kind === 'installed';
  const count = `${chosen.size} ${chosen.size === 1 ? 'tool' : 'tools'}`;
  return (
    <section aria-label={`tools of ${review.server}`} style={{ margin: '8px 0', padding: 8, border: '1px solid var(--amber)', borderRadius: 4, background: 'var(--surface)', fontSize: 'var(--n-fs-meta)' }}>
      {review.state === 'ready' ? (
        <>
          <p style={{ margin: 0 }}>{review.server} answered in {review.connect_ms} ms and offers {review.tools.length} {review.tools.length === 1 ? 'tool' : 'tools'}. {again ? 'The ticked ones are offered now.' : 'It is stopped again and nothing is saved.'} Tool texts are written by the server.</p>
          <label style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '4px 0' }}>
            <input type="checkbox" checked={review.trust === 'full'} disabled={!!busy} onChange={(ev) => look(ev.target.checked ? 'full' : 'read-only')} /> Also allow tools the server does not mark read-only (their calls ask for approval)
          </label>
          <ul aria-label={`choose the tools of ${review.server}`} style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {review.tools.map((t) => (
              <li key={t.name} style={{ padding: '3px 0', overflowWrap: 'anywhere' }}>
                <label style={{ display: 'flex', gap: 6, alignItems: 'baseline' }}>
                  <input type="checkbox" checked={chosen.has(t.name)} disabled={!!busy || t.findings.length > 0} onChange={() => toggle(t.name)} />
                  <bdi style={mono}>{t.name}</bdi>
                </label>
                <div>{t.read_only ? 'Server reports read-only' : t.callable ? 'May make changes' : 'May make changes; not callable at read-only access'} · about {t.prompt_tokens} tokens of each prompt</div>
                {t.findings.length > 0 && <div style={{ color: 'var(--red)' }}>refused by the scan: {t.findings.join(', ')}</div>}
                {t.description && <div dir="auto" style={{ color: 'var(--ink-2)' }}>{t.description}{t.description_cut ? '… (cut)' : ''}</div>}
                {!!t.arguments?.length && <div style={{ color: 'var(--ink-2)' }}>takes <bdi style={mono}>{t.arguments.join(', ')}</bdi>{t.arguments_more ? ` and ${t.arguments_more} more` : ''}</div>}
              </li>
            ))}
          </ul>
          {review.tools_unusable > 0 && <p>{review.tools_unusable} more cannot be used: the server asks for a request header that the MCP specification does not allow.</p>}
          {!!review.holds_keys?.length && <p style={{ color: 'var(--amber)' }}>This server receives real keys: {review.holds_keys.join(', ')}.</p>}
          <p style={{ margin: '4px 0' }}>{count} chosen, about {tokens} tokens of each prompt. A tool the server adds later stays hidden.</p>
        </>
      ) : (
        <>
          <p role="status" style={{ margin: 0, color: 'var(--amber)' }}>{review.server} was not listed; nothing is saved</p>
          <FailureNote failure={review.failure} />
          <Output lines={review.output} />
          {review.state === 'sign_in' && <SignIn name={review.server} oauth={null} next="checking its tools" onChanged={() => look()} />}
          <button className="tool-btn" disabled={!!busy} onClick={() => look()}>check again</button>
        </>
      )}
      {busy && <div role="status">asking the server…</div>}
      {msg && <div role="status" style={{ color: 'var(--amber)' }}>{msg}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        {review.state === 'ready' && <button className="tool-btn" disabled={!!busy} onClick={install}>{again ? `Save ${count}` : `Install with ${count}`}</button>}
        <button className="tool-btn" disabled={busy === 'install'} onClick={onCancel}>{again ? 'Close' : 'Cancel'}</button>
      </div>
    </section>
  );
}

export function InstallCard({ request, onDone, onCancel }: { request: Request; onDone: (msg: string) => void; onCancel: () => void }) {
  const [plan, setPlan] = useState<Plan | null>(null);
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [serverName, setServerName] = useState('');
  const [read, setRead] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const ask = useLook();

  const body = () => ({ ...request, ...(serverName.trim() ? { server_name: serverName.trim() } : {}),
    ...(Object.keys(inputs).length ? { inputs } : {}) });
  const preview = () => {
    setBusy(true); setMsg(null); setRead(false);
    apiPost('/api/admin/mcp/catalog/preview', body(), { admin: true })
      .then((r: any) => setPlan(r.plan))
      .catch((err: any) => { setPlan(null); setMsg(`cannot install · ${fail(err)}`); })
      .finally(() => setBusy(false));
  };
  useEffect(preview, [request.name, request.link_config]);  // eslint-disable-line react-hooks/exhaustive-deps

  const check = () => {
    if (!plan) return;
    setBusy(true); setMsg(null);
    const typed = Object.fromEntries(Object.entries(secrets).filter(([, v]) => v.trim()));
    ask('/api/admin/mcp/catalog/reviews', { ...body(), confirm: plan.digest, ...(Object.keys(typed).length ? { secrets: typed } : {}) })
      .then((found) => { setSecrets({}); setReview(found); })
      .catch((err: any) => {
        setSecrets({});
        if (err?.status === 409 && err?.body?.error === 'plan_changed') { setPlan(err.body.plan); setRead(false); setMsg('what would run changed; read it again'); return; }
        setMsg(`not checked · ${fail(err)}`);
      })
      .finally(() => setBusy(false));
  };

  const remoteOff = plan?.http_client_enabled === false && plan.transport === 'streamable-http';
  const titleId = `install-${request.name}`;
  return (
    <div role="dialog" aria-labelledby={titleId} style={{ margin: '8px 0', padding: 8, border: '1px solid var(--amber)', borderRadius: 4, background: 'var(--surface)' }}>
      <div id={titleId} style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 4 }}>
        install MCP server {request.name}{request.link_config ? ' · from a link, not in the reviewed catalog' : ''}
      </div>
      {review && plan && <ReviewCard first={review} confirmed={{ ...body(), confirm: plan.digest }} onDone={onDone} onCancel={onCancel} />}
      {!plan && busy && <div role="status" style={{ fontSize: 'var(--n-fs-meta)' }}>reading the plan…</div>}
      {plan && !review && (
        <>
          <dl style={{ margin: 0, fontSize: 'var(--n-fs-meta)', display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '2px 8px' }}>
            <dt>Will run</dt><dd data-testid="will-run" style={{ margin: 0, ...mono }}>{plan.will_run}</dd>
            <dt>Source</dt><dd style={{ margin: 0 }}>{plan.origin === 'catalog' ? `Hermes catalog @${(plan.commit || '').slice(0, 8)}` : 'a link (unreviewed)'}</dd>
            <dt>Starts</dt><dd style={{ margin: 0 }}>{plan.starts}</dd>
            <dt>Trust</dt><dd style={{ margin: 0 }}>{plan.trust} (only tools the server marks read-only can be called)</dd>
            {Object.entries(plan.env).map(([k, v]) => <React.Fragment key={k}><dt>env</dt><dd style={{ margin: 0, ...mono }}>{k}={v}</dd></React.Fragment>)}
            {plan.auth === 'oauth' && <><dt>Sign-in</dt><dd style={{ margin: 0 }}>OAuth in your browser, before its tools are listed; the token is sent only to {plan.host || 'this server'}</dd></>}
          </dl>
          {plan.inputs.map((s) => (
            <div key={s.name} style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4 }}>
              <label htmlFor={`in-${s.name}`} style={{ fontSize: 'var(--n-fs-meta)' }}>{s.prompt}</label>
              <input id={`in-${s.name}`} value={inputs[s.name] ?? s.value} onChange={(ev) => setInputs({ ...inputs, [s.name]: ev.target.value })} style={{ ...inpS, minWidth: 220 }} />
            </div>
          ))}
          {plan.inputs.length > 0 && <button className="tool-btn" style={{ marginTop: 4 }} disabled={busy} onClick={preview}>show the plan with these values</button>}
          {plan.secrets.map((s) => (
            <div key={s.name} style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4 }}>
              <label htmlFor={`sec-${s.name}`} style={{ fontSize: 'var(--n-fs-meta)' }}>{s.prompt} <span style={mono}>({s.name})</span>{s.required ? '' : ' · optional'}</label>
              <input id={`sec-${s.name}`} type="password" autoComplete="off" spellCheck={false} value={secrets[s.name] || ''}
                onChange={(ev) => setSecrets({ ...secrets, [s.name]: ev.target.value })} style={{ ...inpS, minWidth: 180 }} />
            </div>
          ))}
          {plan.secrets.length > 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>Secrets are given only to this server. Nerva stores them, encrypted, when you install it; they are never shown again.</div>}
          {plan.secrets.length > 0 && plan.transport === 'stdio' && (
            <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>A local server that would hold a real key is not started. Before you check it, bind the key to its service in security.credential_bindings (with base_env=), or add the server to security.raw_key_servers.</div>
          )}
          {plan.name_taken && (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4, fontSize: 'var(--n-fs-meta)' }}>
              <span>A server named {plan.name} exists and is never overwritten.</span>
              <label htmlFor="mcp-server-name">Install as</label>
              <input id="mcp-server-name" value={serverName} onChange={(ev) => setServerName(ev.target.value)} style={inpS} />
              <button className="tool-btn" disabled={busy || !serverName.trim()} onClick={preview}>check</button>
            </div>
          )}
          {plan.post_install && <details style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}><summary>vendor notes</summary><pre style={{ whiteSpace: 'pre-wrap', margin: 0 }}>{plan.post_install}</pre></details>}
          {remoteOff && (
            <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>Remote MCP servers are switched off on this hub, so it cannot be started. Set JARVIS_MCP_HTTP_CLIENT=1 for the hub, restart it, then come back.</div>
          )}
          <label style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
            <input type="checkbox" checked={read} onChange={(ev) => setRead(ev.target.checked)} /> I have read what will run
          </label>
        </>
      )}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4, color: 'var(--amber)' }}>{msg}</div>}
      {!review && <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" disabled={busy || !plan || remoteOff || !read || plan.needs.length > 0 || (!!plan.name_taken && !serverName.trim())} onClick={check}>Start it and list its tools</button>
        <button className="tool-btn" onClick={onCancel}>Cancel</button>
      </div>}
    </div>
  );
}

function SignIn({ name, oauth, onChanged, next = 'press connect' }: { name: string; oauth: any; onChanged: () => void; next?: string }) {
  const [start, setStart] = useState<any>(null);
  const [pasted, setPasted] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const begin = () => {
    setMsg(null);
    apiPost(`/api/admin/mcp/${encodeURIComponent(name)}/oauth/start`, { redirect: 'hub' }, { admin: true })
      .then((r: any) => { setStart(r); try { window.open(r.authorization_url, '_blank', 'noopener'); } catch { /* the link is shown */ } })
      .catch((err: any) => setMsg(`sign-in not started · ${said(err)}`));
  };
  const relay = () => {
    let url: URL;
    try { url = new URL(pasted.trim()); } catch { setMsg('paste the whole address from the browser'); return; }
    const state = url.searchParams.get('state') || ''; const code = url.searchParams.get('code') || '';
    const error = url.searchParams.get('error') || '';
    const iss = url.searchParams.get('iss');
    apiPost(`/api/admin/mcp/${encodeURIComponent(name)}/oauth/callback`,
      { state, binding: start.binding, ...(code ? { code } : {}), ...(error ? { error } : {}), ...(iss !== null ? { iss } : {}) }, { admin: true })
      .then(() => { setStart(null); setPasted(''); setMsg(`signed in · ${next}`); onChanged(); })
      .catch((err: any) => setMsg(`not signed in · ${said(err)}`));
  };
  // While a sign-in waits, ask the hub every few seconds whether the browser came back.
  useEffect(() => {
    if (!start) return undefined;
    const until = Date.now() + 5 * 60 * 1000;
    const t = setInterval(() => {
      if (Date.now() > until) { clearInterval(t); setStart(null); setMsg('the sign-in expired; start again'); return; }
      apiGet(`/api/admin/mcp/${encodeURIComponent(name)}/oauth`, { admin: true })
        .then((r: any) => { if (r?.signed_in) { clearInterval(t); setStart(null); setMsg(`signed in · ${next}`); onChanged(); } })
        .catch(() => { /* keep waiting */ });
    }, 3000);
    return () => clearInterval(t);
  }, [start, name]);  // eslint-disable-line react-hooks/exhaustive-deps
  const signOut = () => apiDelete(`/api/admin/mcp/${encodeURIComponent(name)}/oauth`, { admin: true })
    .then((r: any) => { setMsg(String(r?.message || 'signed out')); onChanged(); })
    .catch((err: any) => { setMsg(`not signed out · ${said(err)}`); onChanged(); });
  return (
    <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
      {oauth?.signed_in
        ? <>signed in at <span style={mono}>{oauth.as_host}</span>{oauth.expires_at ? ` · until ${showDateTime(oauth.expires_at * 1000)}` : ''}
            <button className="tool-btn" style={{ marginLeft: 6 }} onClick={() => void signOut()}>sign out</button></>
        : <button className="tool-btn" onClick={begin}>sign in</button>}
      {start && (
        <div style={{ marginTop: 4 }}>
          Your browser opens <span style={mono}>{start.authorize_host || start.as_host}</span> (authorization server <span style={mono}>{start.as_host}</span>) (<a href={start.authorization_url} target="_blank" rel="noopener noreferrer">open</a>). The token is sent only to <span style={mono}>{start.server_origin}</span>.
          <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4 }}>
            <label htmlFor={`paste-${name}`}>Browser could not reach the hub? Paste the address it ended on</label>
            <input id={`paste-${name}`} value={pasted} onChange={(ev) => setPasted(ev.target.value)} style={{ ...inpS, minWidth: 200 }} />
            <button className="tool-btn" disabled={!pasted.trim()} onClick={relay}>finish sign-in</button>
          </div>
        </div>
      )}
      {msg && <div role="status" style={{ color: 'var(--ink-2)' }}>{msg}</div>}
    </div>
  );
}

function ElicitationForm({ card, onAnswered }: { card: any; onAnswered: (msg: string) => void }) {
  const fields: any[] = Array.isArray(card.fields) ? card.fields : [];
  const required = new Set<string>(Array.isArray(card.required) ? card.required : []);
  const [vals, setVals] = useState<Record<string, any>>({});
  const [rawJson, setRawJson] = useState('{}');
  const [busy, setBusy] = useState(false);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const submit = () => {
    setErrMsg(null);
    let content: Record<string, any> = {};
    if (fields.length > 0) {
      for (const f of fields) {
        const raw = vals[f.name];
        if (f.type === 'boolean') {
          if (raw !== undefined) content[f.name] = Boolean(raw);
          else if (required.has(f.name)) content[f.name] = false;
        } else if (f.type === 'integer') {
          if (raw !== undefined && String(raw).trim() !== '') content[f.name] = Number.parseInt(String(raw), 10);
        } else if (f.type === 'number') {
          if (raw !== undefined && String(raw).trim() !== '') content[f.name] = Number(raw);
        } else if (raw !== undefined && (String(raw) !== '' || required.has(f.name))) {
          content[f.name] = String(raw);
        }
      }
    } else {
      try {
        const parsed = JSON.parse(rawJson);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setErrMsg('answer must be a JSON object');
          return;
        }
        content = parsed;
      } catch {
        setErrMsg('invalid JSON object');
        return;
      }
    }
    setBusy(true);
    apiPost(`/api/admin/mcp/elicitations/${encodeURIComponent(String(card.id))}/answer`, { content }, { admin: true })
      .then(() => onAnswered(`answered elicitation ${card.id} for ${card.server || 'MCP'}`))
      .catch((err: any) => setErrMsg(`not accepted · ${fail(err)}`))
      .finally(() => setBusy(false));
  };

  return (
    <div style={{ margin: '6px 0', padding: 8, border: '1px solid var(--amber)', borderRadius: 4, background: 'var(--surface)' }}>
      <div style={{ ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginBottom: 4 }}>
        MCP elicitation <span style={mono}>{card.id}</span> · server <b>{card.server || 'mcp'}</b> (untrusted request for input)
      </div>
      {fields.length > 0 ? fields.map((f) => {
        const fid = `elic-${card.id}-${f.name}`;
        const label = `${f.name}${required.has(f.name) ? ' *' : ''}${f.description ? ` — ${f.description}` : ''}`;
        return (
          <div key={f.name} style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4, flexWrap: 'wrap' }}>
            <label htmlFor={fid} style={{ fontSize: 'var(--n-fs-meta)' }}>{label}</label>
            {Array.isArray(f.enum) && f.enum.length > 0 ? (
              <select id={fid} value={vals[f.name] ?? ''} onChange={(ev) => setVals({ ...vals, [f.name]: ev.target.value })} style={inpS}>
                <option value="">choose…</option>
                {f.enum.map((opt: string) => <option key={opt} value={opt}>{opt}</option>)}
              </select>
            ) : f.type === 'boolean' ? (
              <input id={fid} type="checkbox" checked={Boolean(vals[f.name])} onChange={(ev) => setVals({ ...vals, [f.name]: ev.target.checked })} />
            ) : (
              <input id={fid} type={f.type === 'integer' || f.type === 'number' ? 'number' : 'text'} value={vals[f.name] ?? ''}
                onChange={(ev) => setVals({ ...vals, [f.name]: ev.target.value })} style={{ ...inpS, minWidth: 180 }} />
            )}
          </div>
        );
      }) : (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4 }}>
          <label htmlFor={`elic-json-${card.id}`} style={{ fontSize: 'var(--n-fs-meta)' }}>Answer JSON</label>
          <input id={`elic-json-${card.id}`} value={rawJson} onChange={(ev) => setRawJson(ev.target.value)} style={{ ...inpS, minWidth: 220, ...mono }} />
        </div>
      )}
      {errMsg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 4, color: 'var(--amber)' }}>{errMsg}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" disabled={busy} onClick={submit}>send elicitation answer</button>
      </div>
    </div>
  );
}

/** The tokens MCP clients use to reach this hub, and taking them back (H618). */
export function ClientTokens() {
  const tokens = useApi(TOKENS_PATH, true, true);
  const [note, setNote] = useState<string | null>(null);
  const rows: { id: string; subject: string; scopes: string[]; expires_at: number }[] =
    Array.isArray((tokens.d as any)?.tokens) ? (tokens.d as any).tokens : [];
  const revoke = (path: string, done: string) => apiDelete(path, { admin: true })
    .then(() => { setNote(done); tokens.reload(); })
    .catch((err: any) => setNote(`not revoked · ${fail(err)}`));
  return (
    <section aria-labelledby="mcp-client-tokens" style={{ marginTop: 10, fontSize: 'var(--n-fs-meta)' }}>
      <h3 id="mcp-client-tokens" style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', margin: '0 0 4px' }}>Client tokens</h3>
      <p>Tokens this hub issued to MCP clients that connect to it. A revoked token stops working on its next request.</p>
      {tokens.e && <div role="status" style={{ color: 'var(--amber)' }}>not loaded · {String(tokens.e)}</div>}
      {note && <div role="status" style={{ color: 'var(--ink-2)' }}>{note}</div>}
      {tokens.d && rows.length === 0 && <p>No live tokens on record.</p>}
      <ul aria-label="tokens issued to MCP clients" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {rows.map((t) => (
          <li key={t.id} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', padding: '3px 0' }}>
            <bdi style={{ overflowWrap: 'anywhere' }}>{t.subject}</bdi>
            {t.scopes.map((scope) => <Tag key={scope}>{scope}</Tag>)}
            <span>until {showDateTime(t.expires_at * 1000)}</span>
            <button className="tool-btn" style={{ marginLeft: 'auto' }} aria-label={`Revoke the token of ${t.subject}`}
              onClick={() => void revoke(`${TOKENS_PATH}/${encodeURIComponent(t.id)}`, `revoked the token of ${t.subject}`)}>revoke</button>
          </li>
        ))}
      </ul>
      {(tokens.d || tokens.e) && <button className="tool-btn"
        onClick={() => void revoke(TOKENS_PATH, 'revoked every client token')}>revoke all client tokens</button>}
    </section>
  );
}

export function McpPanel() {
  const servers = useApi(MCP_PATH, true, true);
  const [q, setQ] = useState('');
  const catalog = useApi(`${CATALOG_PATH}${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ''}`, true, true);
  const [installing, setInstalling] = useState<Request | null>(() =>
    typeof window !== 'undefined' ? deepLinkRequest(window.location.search) : null);
  const [note, setNote] = useState<string | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const ask = useLook();
  const reviewTools = (name: string) => {
    setNote(`asking ${name} for its tools…`);
    ask(`/api/admin/mcp/${encodeURIComponent(name)}/review`, {})
      .then((found) => { setNote(null); setReview(found); })
      .catch((err: any) => setNote(`not checked · ${fail(err)}`));
  };
  const [consentSessionIds, setConsentSessionIds] = useState<Record<string, string>>({});
  const rows: any[] = Array.isArray((servers.d as any)?.servers) ? (servers.d as any).servers : [];
  const entries: any[] = Array.isArray((catalog.d as any)?.entries) ? (catalog.d as any).entries : [];
  const elicitationCards: any[] = useMemo(() => {
    const cards = Array.isArray((servers.d as any)?.elicitation_cards) ? (servers.d as any).elicitation_cards : [];
    if (cards.length > 0) return cards;
    const ids = Array.isArray((servers.d as any)?.pending_elicitations) ? (servers.d as any).pending_elicitations : [];
    return ids.map((id: string) => ({ id, server: 'mcp', fields: [], required: [] }));
  }, [servers.d]);
  const [tokensMade, setTokensMade] = useState(0);   // a new token: the list is read again
  const reloadAll = () => { servers.reload(); catalog.reload(); };
  const [open, setOpen] = useState<{ name: string; view: 'edit' | 'log' | 'revoke' } | null>(null);
  const [adding, setAdding] = useState(false);
  const toggle = (name: string, view: 'edit' | 'log' | 'revoke') =>
    setOpen((now) => (now?.name === name && now.view === view ? null : { name, view }));
  const finish = (m: string) => { setOpen(null); setAdding(false); setNote(m); reloadAll(); };
  /* The hub answers a failed connect or refresh with 200 and `ok: false`. */
  const outcome = (r: any, done: string) => (r?.ok === false && !r.incomplete
    ? `not done · ${r.failure ? `${r.failure.message} ${r.failure.fix}` : r.message || r.reason || r.error || 'the hub gave no reason'}`
    : r?.message || done);
  const act = (p: Promise<any>, done: string) => p.then((r) => { setNote(outcome(r, done)); reloadAll(); })
    .catch((err: any) => {
      if (err?.status === 409 && ['definition_changed', 'unlisted_tool'].includes(err?.body?.error)) {
        setNote('The tool changed. Review the refreshed listing before granting access.');
        reloadAll();
      } else setNote(`not done · ${said(err)}`);
    });
  const refreshed = (r: any) => (r?.ok === false ? r : { ...r, message: `tools read again · ${['added', 'removed', 'changed']
    .map((k) => (r?.[k]?.length ? `${k}: ${r[k].join(', ')}` : '')).filter(Boolean).join(' · ') || 'no change'}` });
  const commit = useMemo(() => String((catalog.d as any)?.commit || '').slice(0, 8), [catalog.d]);

  return (
    <Card title="MCP SERVERS" live={servers.d ? 'live' : undefined} onReload={reloadAll}
      sub={servers.d ? `${rows.length} configured · catalog ${(catalog.d as any)?.total ?? '…'}${commit ? ` @${commit}` : ''}` : null}>
      {servers.e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(servers.e)}</div>}
      {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{note}</div>}
      {elicitationCards.length > 0 && (
        <section aria-label="Pending MCP elicitations">
          {elicitationCards.map((c) => (
            <ElicitationForm key={c.id} card={c} onAnswered={(m) => { setNote(m); reloadAll(); }} />
          ))}
        </section>
      )}
      {installing && <InstallCard key={`${installing.name} ${installing.link_config || ''}`} request={installing} onCancel={() => setInstalling(null)}
        onDone={(m) => { setInstalling(null); setNote(m); reloadAll(); }} />}
      {adding ? <ServerForm onDone={finish} onReview={(r) => { setAdding(false); setNote(null); setReview(r); }} onCancel={() => setAdding(false)} />
        : <button className="tool-btn" style={{ marginTop: 4 }} onClick={() => setAdding(true)}>add a server</button>}
      {review && <ReviewCard key={review.id} first={review} onCancel={() => setReview(null)}
        onDone={(m) => { setReview((now) => (now?.id === review.id ? null : now)); setNote(m); reloadAll(); }} />}
      <ul aria-label="your MCP servers" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {rows.map((s) => {
          const sid = (consentSessionIds[s.name] || '').trim();
          const onceTotal = Number(s.consent_grants?.once_total || 0);
          const sessionTotal = Number(s.consent_grants?.session_total || 0);
          return (
          <li key={s.name} style={{ padding: '5px 0', borderBottom: '1px solid var(--panel-line)', fontSize: 'var(--n-fs-meta)' }}>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
              <b>{s.name}</b><Tag>{s.transport}</Tag>{s.auth && s.auth !== 'none' && <Tag>{s.auth}</Tag>}
              {s.origin?.catalog && <Tag>catalog</Tag>}
              {s.imported && <Tag>{`imported from ${s.imported}`}</Tag>}
              <Tag c={s.connected || s.health?.connected ? 'var(--green)' : 'var(--ink-2)'}>{s.connected || s.health?.connected ? 'connected' : 'not connected'}</Tag>
              {s.protocol?.version && <Tag>{`MCP ${s.protocol.version}`}</Tag>}
              <span style={{ ...mono, color: 'var(--ink-2)', overflowWrap: 'anywhere' }}>{s.url || s.command}</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
                <button className="tool-btn" onClick={() => void act(apiPost(`/api/admin/mcp/${encodeURIComponent(s.name)}/connect`, {}, { admin: true, timeoutMs: 660_000 }), 'connected')}>{s.connected || s.health?.connected ? 'reconnect' : 'connect'}</button>
                <button className="tool-btn" onClick={() => void act(apiPost(`/api/admin/mcp/${encodeURIComponent(s.name)}/disconnect`, {}, { admin: true }), 'disconnected')}>disconnect</button>
                <button className="tool-btn" onClick={() => void act(apiDelete(`/api/admin/mcp/${encodeURIComponent(s.name)}`, { admin: true }), 'removed')}>remove</button>
              </span>
            </div>
            <ServerFacts server={s} note={connectionNote(s)} revoke={
              <button className="tool-btn" aria-label={`revoke access of ${s.name}`} aria-expanded={open?.name === s.name && open?.view === 'revoke'} onClick={() => toggle(s.name, 'revoke')}>revoke…</button>} />
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 4 }}>
              {(s.connected || s.health?.connected) && <button className="tool-btn" aria-label={`refresh tools of ${s.name}`}
                onClick={() => void act(apiPost(`/api/admin/mcp/${encodeURIComponent(s.name)}/refresh`, {}, { admin: true, timeoutMs: 660_000 }).then(refreshed), 'tools read again')}>refresh tools</button>}
              {s.conversation_only !== true && <button className="tool-btn" aria-label={`edit ${s.name}`} aria-expanded={open?.name === s.name && open?.view === 'edit'} onClick={() => toggle(s.name, 'edit')}>edit or test</button>}
              {s.conversation_only !== true && <button className="tool-btn" aria-label={`choose the tools of ${s.name}`} onClick={() => reviewTools(s.name)}>choose tools…</button>}
              <button className="tool-btn" aria-label={`log of ${s.name}`} aria-expanded={open?.name === s.name && open?.view === 'log'} onClick={() => toggle(s.name, 'log')}>log</button>
            </div>
            {open?.name === s.name && open?.view === 'edit' && <ServerForm key={s.revision} server={s} onDone={finish} onCancel={() => setOpen(null)} />}
            {open?.name === s.name && open?.view === 'log' && <ServerLog name={s.name} />}
            {open?.name === s.name && open?.view === 'revoke' && <RevokeCard name={s.name} onDone={finish} onCancel={() => setOpen(null)} />}
            {Array.isArray(s.tools) && (
              <details style={{ overflowWrap: 'anywhere', marginTop: 6 }}>
                <summary style={{ cursor: 'pointer' }}>{s.tools.length} {s.tools.length === 1 ? 'tool' : 'tools'}</summary>
                <p>{s.trust === 'read-only' ? 'Read-only access. The server declares which tools only read data.'
                  : s.trust === 'full' ? 'Full access. This server setting permits tools that can make changes.'
                  : 'Server access is unknown.'}</p>
                <p>{s.conversation_only === true ? 'Only for the conversation that supplied this server.'
                  : s.conversation_only === false ? 'Configured for the hub.' : 'Connection scope unknown.'}
                  {' '}Individual actions may still need approval.</p>
                {s.require_tool_consent === true && (
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', margin: '4px 0' }}>
                    <span>Runtime consent required ({onceTotal} once · {sessionTotal} session)</span>
                    <input
                      aria-label={`Session ID for ${s.name}`}
                      placeholder="session_id for session consent"
                      value={consentSessionIds[s.name] || ''}
                      onChange={(ev) => setConsentSessionIds((prev) => ({ ...prev, [s.name]: ev.target.value }))}
                      style={{ ...inpS, maxWidth: 180 }}
                    />
                    {(onceTotal > 0 || sessionTotal > 0) && (
                      <button
                        className="tool-btn"
                        onClick={() => void act(apiDelete(`/api/admin/mcp/${encodeURIComponent(s.name)}/consent`, { admin: true }), 'consent revoked')}
                      >
                        Revoke all consent
                      </button>
                    )}
                  </div>
                )}
                {s.imported && <p>This server came with an import. It stays off, also after a restart, until you connect it or choose its tools here. Its keys and headers did not come along: edit it and type the ones it needs.</p>}
                {s.tools.length === 0 && <p>{!s.connected ? 'No tools listed. Check the connection and reload.'
                  : s.tools_hidden || s.tools_unusable ? 'Connected. No tool of this server can be used.'
                  : 'Connected. This server offers no tools.'}</p>}
                {s.tools_hidden > 0 && <p>{s.tools_hidden === 1 ? '1 tool is' : `${s.tools_hidden} tools are`} hidden by your {Array.isArray(s.tools_selected) ? 'choice' : 'filter'} for this server.</p>}
                {s.tools_unusable > 0 && <p>{s.tools_unusable === 1 ? '1 tool is' : `${s.tools_unusable} tools are`} left out: the server asks for a request header that the MCP specification does not allow.</p>}
                {s.tools.length > 0 && <>
                  {typeof s.options?.max_chat_spend_usd === 'number' && (
                    <p>Per-chat spend ceiling: ${s.options.max_chat_spend_usd.toFixed(2)} USD.</p>
                  )}
                  <p>Cost per call is unknown unless a tool tariff is configured. Check the provider before use.</p>
                  <ul aria-label={`Tools listed by ${s.name}`}>
                    {s.tools.map((t: { name: string; description?: string; definition_digest?: string; input_schema?: unknown; read_only?: boolean; cost_usd?: number | null; price_status?: string }) => {
                      const priceInfo = s.tool_prices?.[t.name];
                      const costUsd = typeof t.cost_usd === 'number' ? t.cost_usd : (typeof priceInfo?.cost_usd === 'number' ? priceInfo.cost_usd : null);
                      const priceText = costUsd === null ? 'Price unknown' : (costUsd === 0 ? 'Free ($0.00 / call)' : `$${costUsd.toFixed(2)} / call`);
                      const reviewed = /^[a-f0-9]{64}$/.test(t.definition_digest ?? "");
                      const needsConsent = s.require_tool_consent === true && s.trust !== 'read-only' && t.read_only !== true;
                      return (
                        <li key={t.name} style={{ marginBottom: 6 }}>
                          <bdi style={mono}>{t.name}</bdi>
                          <div>{t.read_only === true ? 'Server reports read-only'
                            : s.trust === 'read-only' ? 'Blocked by the read-only setting' : 'May make changes'} · {priceText}</div>
                          {t.description && <div dir="auto" style={{ color: 'var(--ink-2)' }}>{t.description}</div>}
                          {needsConsent && (reviewed
                            ? <details><summary>Review tool inputs</summary>
                                <pre style={{whiteSpace:'pre-wrap', overflowWrap:'anywhere'}}>{JSON.stringify(t.input_schema, null, 2)}</pre>
                              </details>
                            : <p>Update the hub and reload this list to review the tool before granting access.</p>)}
                          {needsConsent && (
                            <div style={{ display: 'flex', gap: 4, marginTop: 4, flexWrap: 'wrap' }}>
                              <button
                                className="tool-btn"
                                disabled={!reviewed}
                                aria-label={`Allow ${t.name} once`}
                                onClick={() => void act(apiPost(`/api/admin/mcp/${encodeURIComponent(s.name)}/consent`, { tool: t.name, definition_digest: t.definition_digest, duration: 'once', ...(sid ? { session_id: sid } : {}) }, { admin: true }), `allowed ${t.name} once`)}
                              >
                                Allow once
                              </button>
                              <button
                                className="tool-btn"
                                aria-label={`Allow ${t.name} for session`}
                                disabled={!reviewed || !sid}
                                onClick={() => void act(apiPost(`/api/admin/mcp/${encodeURIComponent(s.name)}/consent`, { tool: t.name, definition_digest: t.definition_digest, duration: 'session', session_id: sid }, { admin: true }), `allowed ${t.name} for session`)}
                              >
                                Allow session
                              </button>
                              <button
                                className="tool-btn"
                                aria-label={`Revoke consent for ${t.name}`}
                                onClick={() => void act(apiDelete(`/api/admin/mcp/${encodeURIComponent(s.name)}/consent?tool=${encodeURIComponent(t.name)}`, { admin: true }), `revoked ${t.name}`)}
                              >
                                Revoke
                              </button>
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </>}
              </details>
            )}
            {Array.isArray(s.secrets) && s.secrets.length > 0 && (
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>secrets: {s.secrets.map((x: any) => `${x.name} ${x.set ? 'set' : 'not set'}`).join(' · ')}</div>
            )}
            {s.transport === 'streamable-http' && <SignIn name={s.name} oauth={s.oauth} onChanged={reloadAll} />}
          </li>
          );
        })}
        {servers.d && rows.length === 0 && <li style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>No MCP servers yet.</li>}
      </ul>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', margin: '10px 0 4px' }}>
        <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>CATALOG</span>
        <label htmlFor="mcp-catalog-search" style={{ fontSize: 'var(--n-fs-meta)' }}>Find</label>
        <input id="mcp-catalog-search" value={q} onChange={(ev) => setQ(ev.target.value)} style={{ ...inpS, minWidth: 140 }} />
      </div>
      {catalog.e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>catalog not loaded · {String(catalog.e)}</div>}
      <ul aria-label="MCP catalog" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {entries.map((c) => (
          <li key={c.name} style={{ display: 'flex', gap: 6, alignItems: 'center', padding: '4px 0', borderBottom: '1px solid var(--panel-line)', fontSize: 'var(--n-fs-meta)' }}>
            <b>{c.name}</b><Tag>{c.auth === 'oauth' ? 'sign-in' : c.auth === 'none' ? 'no account' : c.auth}</Tag>
            <span style={{ color: 'var(--ink-2)' }}>{c.description}</span>
            {c.installed ? <Tag c="var(--green)">installed</Tag>
              : c.status === 'ok' ? <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => setInstalling({ name: c.name })} aria-label={`install ${c.name}`}>install…</button>
              : <Tag c="var(--red)">{c.status}</Tag>}
          </li>
        ))}
      </ul>
      <McpInbound onToken={() => setTokensMade((n) => n + 1)} />
      <ClientTokens key={tokensMade} />
    </Card>
  );
}
