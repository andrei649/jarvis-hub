/* Manage one MCP server (H150, H205) — the form that tests, adds and edits a server, the
   words for a failure, and the server's log.

   - A failure comes from the hub with its class: `auth` (sign in or type the key again),
     `configuration` (the address, the command or a setting is wrong), `outage` (the settings
     may be right; the server does not answer), `incompatible`, `stopped`.
   - Test (`POST …/probe`, or `…/{name}/probe` for a saved server): connects, lists the tools
     and closes. Nothing is saved and no tool is called.
   - Add: `POST /api/admin/mcp/reviews` starts it and opens the review of its tools (ReviewCard in
     ./mcp), which installs it with the ones the owner ticks. Nothing is saved before that.
   - Save an edit: `PATCH …/{name}` with only the fields that changed and
     the revision this form was opened on, so it never overwrites a newer change.
   - A secret is typed into a password field, sent once, stored encrypted on the hub, and
     never read back here.
*/
import React, { useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPatch, apiPost } from '../api/client';
import { Tag, inpS, mono, refusalReason } from '../panel-kit';
import { showDateTime } from '../clock';

const META = { fontSize: 'var(--n-fs-meta)' };
/* A test and a connect wait for the server's own connect timeout. */
const WAIT_MS = 660_000;

export type Failure = { class: string; reason: string; detail?: string; message: string; fix: string };

type ReviewTool = {
  name: string; description: string; description_cut?: boolean; arguments?: string[]; arguments_more?: number;
  read_only: boolean; utility?: boolean; findings: string[]; prompt_tokens: number; callable: boolean; suggested: boolean;
};
export type Review = {
  id: string; server: string; kind: string; state: 'ready' | 'sign_in' | 'failed'; failure: Failure | null; output?: string[]; trust: string;
  tools: ReviewTool[]; listing: string | null; tools_unusable: number; connect_ms: number | null; protocol: string | null;
  holds_keys?: string[];
};

export const endReview = (id: string) => {
  void apiDelete(`/api/admin/mcp/reviews/${encodeURIComponent(id)}`, { admin: true }).catch(() => { /* it ends by itself */ });
};

/** Ask the hub to start a server and list its tools. The look belongs to the card that asked: when that card
    goes away, or asks again, the request is given up (the hub then stops the server and forgets the typed keys)
    and an answer that was already on its way is ended, never shown. */
export function useLook(): (path: string, body: unknown) => Promise<Review> {
  const asking = useRef<AbortController | null>(null);
  useEffect(() => () => asking.current?.abort(), []);
  return (path, body) => {
    asking.current?.abort();
    const mine = new AbortController();
    asking.current = mine;
    return new Promise((answer, refuse) => {             // given up: neither, nobody waits any more
      apiPost(path, body, { admin: true, timeoutMs: WAIT_MS, signal: mine.signal }).then((r: any) => {
        if (mine.signal.aborted) endReview(r.review.id); else answer(r.review);
      }).catch((err: any) => { if (!mine.signal.aborted) refuse(err); });
    });
  };
}

const CLASS_WORDS: Record<string, string> = {
  auth: 'sign-in problem', configuration: 'settings problem', outage: 'server unavailable',
  incompatible: 'not compatible', stopped: 'stopped',
};

/** What the hub answered, in its own words when it gave some. */
export function said(err: any): string {
  const message = err?.body?.message;
  return typeof message === 'string' && message.trim() ? message : refusalReason(err, String(err?.status || 'error'));
}

export function FailureNote({ failure }: { failure?: Failure | null }) {
  if (!failure) return null;
  return (
    <div style={{ ...META, marginTop: 4, overflowWrap: 'anywhere' }}>
      <Tag c={failure.class === 'stopped' ? 'var(--ink-2)' : 'var(--amber)'}>{CLASS_WORDS[failure.class] || failure.class}</Tag>
      {' '}{failure.message} {failure.fix}{' '}
      <span style={{ ...mono, color: 'var(--ink-2)' }}>({failure.detail || failure.reason})</span>
    </div>
  );
}

const list = (text: string) => text.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);

type Draft = {
  name: string; remote: boolean; url: string; command: string; trust: string; ask: boolean; auth: string; keyHeader: string;
  allow: string; deny: string; timeout: string; key: string; secretName: string; secretValue: string; removed: string[]; keep: boolean;
};

const draftOf = (s: any): Draft => ({
  name: s?.name || '', remote: s ? s.transport === 'streamable-http' : true, url: s?.url || '', command: s?.command || '',
  trust: s?.trust || 'read-only', ask: s?.require_tool_consent === true, auth: s?.auth || 'none', keyHeader: s?.key_header || '',
  allow: (s?.tools_allow || []).join('\n'), deny: (s?.tools_deny || []).join('\n'),
  timeout: s?.options?.timeout ? String(s.options.timeout) : '', key: '', secretName: '', secretValue: '', removed: [], keep: false,
});

/** The request body: every field for a new server, only the changed ones for an edit. */
export function bodyOf(d: Draft, server?: any): Record<string, any> {
  const was = server ? draftOf(server) : null;
  const body: Record<string, any> = {};
  const put = (field: string, changed: boolean, value: any) => { if (!was || changed) body[field] = value; };
  if (!was) body.name = d.name.trim();
  if (d.remote !== was?.remote) body.transport = d.remote ? 'streamable-http' : 'stdio';
  if (d.remote) {
    put('url', d.url.trim() !== was?.url, d.url.trim());
    put('auth', d.auth !== was?.auth, d.auth);
    if (d.auth === 'api_key' && d.keyHeader.trim() && d.keyHeader.trim() !== was?.keyHeader) body.key_header = d.keyHeader.trim();
  } else put('command', d.command.trim() !== was?.command, d.command.trim());
  put('trust', d.trust !== was?.trust, d.trust);
  if (d.ask !== (was?.ask ?? false)) body.require_tool_consent = d.ask;
  if (d.allow.trim() !== (was?.allow || '')) body.tools_allow = list(d.allow).length ? list(d.allow) : null;
  if (d.deny.trim() !== (was?.deny || '')) body.tools_deny = list(d.deny).length ? list(d.deny) : null;
  if (d.timeout.trim() !== (was?.timeout || '')) body.timeout = d.timeout.trim() ? Number(d.timeout) : null;
  const secrets: Record<string, string | null> = Object.fromEntries(d.removed.map((n) => [n, null]));
  if (d.remote && d.auth === 'api_key' && d.key.trim()) secrets[keyName(server)] = d.key;
  if (!d.remote && d.secretName.trim() && d.secretValue.trim()) secrets[d.secretName.trim()] = d.secretValue;
  if (Object.keys(secrets).length) body.secrets = secrets;
  if (d.keep) body.keep_secrets = true;
  return body;
}

const keyName = (server: any): string => (server?.auth === 'api_key' && server.secrets?.[0]?.name) || 'API_KEY';

const origin = (url: string) => { try { return new URL(url).origin; } catch { return url; } };

export function ServerForm({ server, onDone, onReview, onCancel }: { server?: any; onDone: (msg: string) => void; onReview?: (r: Review) => void; onCancel: () => void }) {
  const [d, setD] = useState<Draft>(() => draftOf(server));
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const [tested, setTested] = useState<any>(null);
  const first = useRef<HTMLElement | null>(null);
  useEffect(() => { first.current?.querySelector<HTMLElement>('input, select')?.focus(); }, []);
  const set = (part: Partial<Draft>) => { setD({ ...d, ...part }); setTested(null); };
  const id = (field: string) => `mcp-form-${server?.name || 'new'}-${field}`;
  const held: string[] = (server?.secrets || []).filter((x: any) => x.set).map((x: any) => x.name);
  // H502: variables the saved entry declares that keep the server from starting; the owner types
  // each as a key above, or takes it out here.
  const undelivered: { name: string; why: string }[] = (server?.undelivered_env || []).filter((v: any) => !held.includes(v.name));
  const moved = !!server && (d.remote !== (server.transport === 'streamable-http')
    || (d.remote ? origin(d.url.trim()) !== origin(server.url || '') : d.command.trim() !== (server.command || '')));
  const body = bodyOf(d, server);
  const ready = (server || d.name.trim()) && (d.remote ? d.url.trim() : d.command.trim());
  const name = encodeURIComponent(server?.name || '');

  const test = () => {
    setBusy('test'); setMsg(null); setTested(null);
    apiPost(server ? `/api/admin/mcp/${name}/probe` : '/api/admin/mcp/probe', body, { admin: true, timeoutMs: WAIT_MS })
      .then((r: any) => setTested(r)).catch((err: any) => setMsg(`not tested · ${said(err)}`)).finally(() => setBusy(''));
  };
  /* A new server is saved from the review of its tools; one that does not answer keeps this form. */
  const ask = useLook();
  const look = () => {
    setBusy('save'); setMsg(null); setTested(null);
    ask('/api/admin/mcp/reviews', body).then((review) => {
      if (review.state !== 'failed') { onReview?.(review); return; }
      setTested({ ok: false, failure: review.failure, output: review.output });
      endReview(review.id);
    }).catch((err: any) => setMsg(`not saved · ${said(err)}`)).finally(() => setBusy(''));
  };
  const save = () => {
    setBusy('save'); setMsg(null);
    apiPatch(`/api/admin/mcp/${name}`, { ...body, revision: server.revision }, { admin: true, timeoutMs: WAIT_MS }).then((r: any) => onDone(`${r?.message || 'saved'}${r?.failure ? ` · ${r.failure.message} ${r.failure.fix}` : ''}`))
      .catch((err: any) => setMsg(`not saved · ${said(err)}`)).finally(() => setBusy(''));
  };

  const field = (name: string, label: string, input: React.ReactNode) => (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 4, flexWrap: 'wrap' }}>
      <label htmlFor={id(name)} style={{ ...META, minWidth: 110 }}>{label}</label>{input}
    </div>
  );
  const text = (name: keyof Draft, extra: any = {}) => (
    <input id={id(name)} value={d[name] as string} spellCheck={false} onChange={(ev) => set({ [name]: ev.target.value } as Partial<Draft>)}
      style={{ ...inpS, minWidth: 220, flex: 1 }} {...extra} />
  );
  return (
    <section ref={first} aria-label={server ? `edit ${server.name}` : 'add an MCP server'}
      style={{ margin: '8px 0', padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4, background: 'var(--surface)' }}>
      {!server && field('name', 'Name', text('name', { maxLength: 64 }))}
      {field('kind', 'Kind', (
        <select id={id('kind')} value={d.remote ? 'remote' : 'local'} onChange={(ev) => set({ remote: ev.target.value === 'remote' })} style={inpS}>
          <option value="remote">remote (an address)</option><option value="local">local (a program on the hub)</option>
        </select>))}
      {d.remote ? <>
        {field('url', 'Address', text('url', { placeholder: 'https://…/mcp' }))}
        {field('auth', 'Sign-in', (
          <select id={id('auth')} value={d.auth} onChange={(ev) => set({ auth: ev.target.value })} style={inpS}>
            <option value="none">none</option><option value="api_key">a key</option><option value="oauth">OAuth in the browser</option>
          </select>))}
        {d.auth === 'api_key' && <>
          {field('key', held.length ? 'New key' : 'Key', text('key', { type: 'password', autoComplete: 'off', placeholder: held.length ? 'set; leave empty to keep it' : '' }))}
          {field('keyHeader', 'Key header', text('keyHeader', { placeholder: 'Authorization (Bearer)' }))}
        </>}
      </> : <>
        {field('command', 'Command', text('command', { style: { ...inpS, ...mono, minWidth: 260, flex: 1 } }))}
        {field('secretName', 'Secret name', text('secretName', { placeholder: 'ACME_API_KEY' }))}
        {field('secretValue', 'Secret value', text('secretValue', { type: 'password', autoComplete: 'off' }))}
        {held.map((name) => (
          <label key={name} style={{ ...META, display: 'flex', gap: 6, marginTop: 4 }}>
            <input type="checkbox" checked={d.removed.includes(name)}
              onChange={(ev) => set({ removed: ev.target.checked ? [...d.removed, name] : d.removed.filter((n) => n !== name) })} />
            delete the stored {name}
          </label>
        ))}
      </>}
      {undelivered.map((v) => (
        <label key={v.name} style={{ ...META, display: 'flex', gap: 6, marginTop: 4, overflowWrap: 'anywhere' }}>
          <input type="checkbox" checked={d.removed.includes(v.name)}
            onChange={(ev) => set({ removed: ev.target.checked ? [...d.removed, v.name] : d.removed.filter((n) => n !== v.name) })} />
          <span>remove {v.name} from the saved entry ({v.why})</span>
        </label>
      ))}
      {field('trust', 'Trust', (
        <select id={id('trust')} value={d.trust} onChange={(ev) => set({ trust: ev.target.value })} style={inpS}>
          <option value="read-only">read-only tools</option><option value="full">all tools (changes ask for approval)</option>
        </select>))}
      <label style={{ ...META, display: 'flex', gap: 6, marginTop: 4 }}>
        <input type="checkbox" checked={d.ask} onChange={(ev) => set({ ask: ev.target.checked })} /> Ask before each tool that can make changes
      </label>
      {d.ask && <div style={{ ...META, color: 'var(--ink-2)' }}>{d.trust === 'full'
        ? 'Before you accept the approval card of such a call, press Allow once or Allow session for it on this page. Otherwise the call is refused. A restart of the hub ends what you allowed. The server says which of its tools only read; those are not asked about.'
        : 'At read-only trust such calls are refused anyway. This counts once Trust is set to all tools.'}</div>}
      {field('allow', 'Only tools', text('allow', { placeholder: 'all; or names and patterns, comma separated' }))}
      {field('deny', 'Hide tools', text('deny'))}
      {field('timeout', 'Timeout (s)', text('timeout', { inputMode: 'decimal' }))}
      {moved && (
        <div style={{ ...META, color: 'var(--amber)', marginTop: 6 }}>
          This server will point somewhere else. Its sign-in, its released tools and the guests' use of it end.
          {held.length > 0 && (
            <label style={{ display: 'flex', gap: 6, marginTop: 4 }}>
              <input type="checkbox" checked={d.keep} onChange={(ev) => set({ keep: ev.target.checked })} />
              give {held.join(', ')} to the new {d.remote ? 'address' : 'program'} too
            </label>
          )}
        </div>
      )}
      {tested && (
        <div role="status" style={{ ...META, marginTop: 6 }}>
          {tested.ok ? `it connects: ${tested.tools_count} ${tested.tools_count === 1 ? 'tool' : 'tools'}. Nothing was saved or called.` : 'it does not connect'}
          <FailureNote failure={tested.failure} />
          {tested.ok && <ul aria-label="tools found by the test" style={{ margin: '4px 0', paddingLeft: 18 }}>
            {tested.tools.map((t: any) => <li key={t.name}><bdi style={mono}>{t.name}</bdi> · {t.read_only ? 'read-only' : 'may make changes'}{t.offered ? '' : ' · not offered'}</li>)}
          </ul>}
          <Output lines={tested.output} />
        </div>
      )}
      {msg && <div role="status" style={{ ...META, color: 'var(--amber)', marginTop: 4 }}>{msg}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" disabled={!ready || !!busy} onClick={test}>{busy === 'test' ? 'testing…' : 'test'}</button>
        <button className="tool-btn" disabled={!ready || !!busy || (!!server && Object.keys(body).length === 0)} onClick={server ? save : look}>{server ? 'save' : busy === 'save' ? 'asking the server…' : 'choose its tools…'}</button>
        <button className="tool-btn" onClick={onCancel}>cancel</button>
      </div>
      {!server && !d.remote && <div style={{ ...META, color: 'var(--ink-2)', marginTop: 4 }}>Both start this program on the hub. Nothing is saved until you install it with the tools you choose.</div>}
    </section>
  );
}

export function Output({ lines }: { lines?: string[] }) {
  if (!lines?.length) return null;
  return <>
    <div>Its error output, secrets masked:</div>
    <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: 0, maxHeight: 220, overflowY: 'auto' }}>{lines.join('\n')}</pre>
  </>;
}

export function ServerLog({ name }: { name: string }) {
  const [log, setLog] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const read = () => apiGet(`/api/admin/mcp/${encodeURIComponent(name)}/log`, { admin: true })
    .then((r: any) => { setLog(r); setMsg(null); }).catch((err: any) => setMsg(`log not loaded · ${said(err)}`));
  useEffect(() => { void read(); }, [name]);  // eslint-disable-line react-hooks/exhaustive-deps
  const events: any[] = [...(log?.events || [])].reverse();
  return (
    <section aria-label={`log of ${name}`} style={{ ...META, margin: '6px 0', padding: 8, border: '1px solid var(--panel-line)', borderRadius: 4 }}>
      {msg && <div role="status" style={{ color: 'var(--amber)' }}>{msg}</div>}
      {log && events.length === 0 && <div>Nothing has happened since the hub started.</div>}
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {events.map((e, i) => (
          <li key={`${e.at}-${i}`}>
            <time dateTime={new Date(e.at * 1000).toISOString()}>{showDateTime(e.at * 1000)}</time> {String(e.event).replace('_', ' ')}{e.count > 1 ? ` ×${e.count}` : ''}
            <FailureNote failure={e.failure} />
          </li>
        ))}
      </ul>
      <Output lines={log?.output} />
      <button className="tool-btn" style={{ marginTop: 4 }} onClick={() => void read()}>reload log</button>
    </section>
  );
}

/** Ends every grant of a server; the owner confirms in place, and may delete its keys too. */
export function RevokeCard({ name, onDone, onCancel }: { name: string; onDone: (msg: string) => void; onCancel: () => void }) {
  const [credentials, setCredentials] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const revoke = () => {
    setBusy(true);
    apiPost(`/api/admin/mcp/${encodeURIComponent(name)}/revoke`, { credentials }, { admin: true })
      .then((r: any) => onDone(String(r?.message || 'revoked')))
      .catch((err: any) => { setMsg(`not revoked · ${said(err)}`); setBusy(false); });
  };
  return (
    <section aria-label={`revoke ${name}`} style={{ ...META, margin: '6px 0', padding: 8, border: '1px solid var(--amber)', borderRadius: 4 }}>
      Disconnects {name} and ends what it was given: tool consents, released tools, guests' use, and approvals that have not run. Its settings stay.
      <label style={{ display: 'flex', gap: 6, marginTop: 4 }}>
        <input type="checkbox" checked={credentials} onChange={(ev) => setCredentials(ev.target.checked)} /> also delete its stored secrets and sign out
      </label>
      {msg && <div role="status" style={{ color: 'var(--amber)' }}>{msg}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
        <button className="tool-btn" disabled={busy} onClick={revoke}>revoke access</button>
        <button className="tool-btn" onClick={onCancel}>keep</button>
      </div>
    </section>
  );
}
