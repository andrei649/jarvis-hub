/* Account sign-ins in the Integrations list (H158): Google (mail and calendar), Spotify and
   Nous, next to the ChatGPT plan, which has its own row. Each can be connected and
   disconnected here. A sign-in happens on the provider's own page; no password or token
   passes through this one. A provider that asks for the owner's own app first (a client id,
   and a secret where it has one) takes both here too; the secret is never shown again. */
import React, { useEffect, useRef, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Tag, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { AccountConnect, Progress, signInWord } from './account-connect';
import { sentence } from './model-in-use';

const small = { fontSize: 'var(--n-fs-meta)' } as const;
const row = { borderBottom: '1px solid var(--panel-line)', padding: '5px 0' } as const;
const head = { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', ...small } as const;

type Service = { connected: boolean; label: string; configured?: boolean; needs?: string[]; damaged?: boolean; redirect_uri?: string;
  /** What the stored sign-in is worth: the provider can have ended it, or it ran out. */
  state?: 'not_connected' | 'connected' | 'expired' | 'revoked' | 'unreadable';
  /** The newest sign-in begun for this service. */
  sign_in?: Progress;
  /** Google is signed in, without the permission this service needs. */
  missing_permission?: boolean };
type AppValue = { name: string; part: 'client_id' | 'client_secret'; set: boolean; source: 'env' | 'hub' | 'managed' | null };
export type AccountApp = { name: string; values: AppValue[]; page: string; redirect_uri: string };
export type AccountApps = Record<string, AccountApp>;
const missing = (app?: AccountApp) => !!app && app.values.some((v) => !v.set);
const PART = { client_id: 'client id', client_secret: 'client secret' } as const;
const SERVICES: Array<{ id: string; name: string; use: string; words: string; also: string }> = [
  { id: 'gmail', name: 'Gmail', use: 'reads and drafts mail', words: 'google gmail mail account', also: 'Google Calendar' },
  { id: 'calendar', name: 'Google Calendar', use: 'reads and writes events', words: 'google calendar account', also: 'Gmail' },
  { id: 'spotify', name: 'Spotify', use: 'controls playback', words: 'spotify music account', also: '' },
];
const NOUS_WORDS = 'nous portal account model';
const matches = (words: string, q: string) => !q.trim() || words.includes(q.trim().toLowerCase());
/** Whether any account row fits *q* (for the list's "nothing matches"). */
export const accountsMatch = (q: string) => [...SERVICES.map((s) => s.words), NOUS_WORDS].some((w) => matches(w, q));

/** Only a provider's own https page opens; anything else the hub answers is not a link. */
function pageUrl(value: unknown): string | null {
  try {
    const url = new URL(String(value));
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

/** The owner's own app at a provider: what is missing is asked for, what was saved here can go. */
function AppForm({ id, account, app, onChanged }: { id: string; account: string; app: AccountApp; onChanged: () => void }) {
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const path = `/api/admin/integrations/apps/${id}`;
  const open = app.values.filter((v) => !v.set);
  const here = app.values.some((v) => v.source === 'hub');
  const run = (call: Promise<any>, done: string) => {
    setBusy(true); setMsg('');
    return call.then(() => { setTyped({}); setMsg(done); onChanged(); })
      .catch((err: any) => setMsg(`not done · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  const save = (ev: React.FormEvent) => {
    ev.preventDefault();
    void run(apiPut(path, Object.fromEntries(open.map((v) => [v.part, (typed[v.part] || '').trim()])), { admin: true }), 'saved · you can connect now');
  };
  return (
    <div style={{ ...small, marginTop: 4 }}>
      {open.length > 0 && <>
        <div>
          {app.name} asks for your own app first.{' '}
          {app.page && <a href={app.page} target="_blank" rel="noopener noreferrer">make one at {app.name}</a>}
          {app.redirect_uri && <> Give it the redirect address <span style={mono}>{app.redirect_uri}</span>.</>}
        </div>
        <form onSubmit={save} aria-label={`your ${app.name} app for ${account}`} style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
          {open.map((v) => <React.Fragment key={v.name}>
            <label htmlFor={`app-${account}-${v.part}`}>{app.name} {PART[v.part]}</label>
            <input id={`app-${account}-${v.part}`} type={v.part === 'client_secret' ? 'password' : 'text'} autoComplete="off" spellCheck={false}
              value={typed[v.part] || ''} onChange={(ev) => setTyped({ ...typed, [v.part]: ev.target.value })} style={{ ...inpS, minWidth: 160 }} />
          </React.Fragment>)}
          <button className="tool-btn" type="submit" disabled={busy || open.some((v) => !(typed[v.part] || '').trim())}>save the app</button>
        </form>
      </>}
      {here && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="remove your app" ariaLabel={`remove your ${app.name} app from ${account}`} busy={busy}
        armedLabel="yes, remove it" prompt={`Nerva forgets the ${app.values.map((v) => PART[v.part]).join(' and ')}; you cannot connect until you enter them again.`}
        onConfirm={() => run(apiDelete(path, { admin: true }), 'removed')} />}
      {msg && <div role="status">{msg}</div>}
    </div>
  );
}

function ServiceRow({ service, state, app, appId, poll, reload }: {
  service: typeof SERVICES[number]; state?: Service; app?: AccountApp; appId: string; poll: () => void; reload: () => void }) {
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  // Without the owner's own app at the provider, its page would only show an error.
  const offered = !!state && !state.connected && state.configured !== false;
  const ended = state?.state === 'revoked' || state?.state === 'expired';
  const post = (path: string, done: (r: any) => string) => {
    setBusy(true); setMsg('');
    return apiPost(path, {}, { admin: true })
      .then((r) => setMsg(done(r)))
      .catch((err: any) => setMsg(`not done · ${sentence(err)}`))
      .finally(() => { setBusy(false); reload(); });
  };
  const disconnect = () => post(`/api/oauth/${service.id}/disconnect`, (r) => {
    const env = Array.isArray(r?.env_still_set) && r.env_still_set.length
      ? ` It comes back at the next start while ${r.env_still_set.join(', ')} is set on the hub.` : '';
    const there = r?.ended_at_provider ? 'Google ended the sign-in too.'
      : service.id === 'spotify' ? 'Spotify keeps its own record: remove the app at spotify.com/account/apps.'
        : 'Google could not be asked to end it: remove the app at myaccount.google.com/connections.';
    return `Disconnected. ${state?.damaged && !r?.ended_at_provider && service.id !== 'spotify'
      ? 'The stored sign-in could not be read, so Google was not asked to end it: remove the app at myaccount.google.com/connections.' : there}${env}`;
  });
  return (
    <li aria-label={service.name} style={row}>
      <div style={head}>
        <span>{service.name}</span><Tag>account</Tag>
        <Tag c={state?.connected ? 'var(--green)' : 'var(--ink-2)'}>{state ? signInWord(state) : 'not known'}</Tag>
        <span style={{ color: 'var(--ink-2)' }}>{service.use}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center' }}>
          {(state?.connected || state?.damaged || state?.missing_permission || ended) && <>
                {state.connected && <button className="tool-btn" disabled={busy} aria-label={`renew the ${service.name} sign-in`}
                  onClick={() => void post(`/api/oauth/refresh?service=${service.id}`, (r) => (r?.ok ? 'The sign-in was renewed.' : `not renewed · ${r?.error || 'disconnect, then connect again'}`))}>renew</button>}
                <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="disconnect" ariaLabel={`disconnect ${service.name}`} busy={busy}
                  armedLabel="yes, disconnect" onConfirm={disconnect}
                  prompt={service.also ? `One Google sign-in serves both: ${service.also} is disconnected too.` : 'Nerva forgets this sign-in.'} />
              </>}
        </span>
        {/* Kept while connected: the row says there how the sign-in went. */}
        {state && state.configured !== false && <AccountConnect service={service.id} name={service.name}
          connected={state.connected} progress={state.sign_in} poll={poll} onChanged={reload} />}
      </div>
      {ended && <div style={{ ...small, marginTop: 4 }}>
        {state?.state === 'revoked' ? 'The provider no longer accepts this sign-in: it ran out or was withdrawn there.' : 'This sign-in ran out and cannot be renewed.'} Connect again, or disconnect to remove it.
      </div>}
      {state?.damaged && <div style={{ ...small, marginTop: 4 }}>The stored sign-in cannot be read. Connect again, or disconnect to remove it.</div>}
      {state?.missing_permission && <div style={{ ...small, marginTop: 4 }}>
        Nerva is signed in to Google, but without permission for {service.name}. Connect again and leave every box on Google's page ticked.
      </div>}
      {app ? state && !state.connected && <AppForm id={appId} account={service.id} app={app} onChanged={reload} />
        : state?.configured === false && !state.connected && <div style={{ ...small, marginTop: 4 }}>
          To connect, set <span style={mono}>{(state.needs || []).join(', ')}</span> on the hub first; they come from your own app at the provider.
        </div>}
      {service.also && !state?.connected && !state?.missing_permission && offered && <div style={{ ...small, marginTop: 4, color: 'var(--ink-2)' }}>
        One Google sign-in serves both: it asks for {service.also} too.
      </div>}
      {msg && <div role="status" style={{ ...small, marginTop: 4 }}>{msg}</div>}
    </li>
  );
}

type Nous = { authenticated?: boolean; usable?: boolean };
type Login = { login_id: string; user_code: string; verification_uri?: string; verification_uri_complete?: string };

function NousRow({ app, onChanged }: { app?: AccountApp; onChanged: () => void }) {
  const [profile, setProfile] = useState('default');
  const [state, setState] = useState<Nous | null>(null);
  const [login, setLogin] = useState<Login | null>(null);
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  // The sign-in being waited for. An answer that arrives after "stop waiting", or after the
  // page was closed, is for an older one and starts nothing.
  const waiting = useRef(0);
  const stop = () => { waiting.current += 1; window.clearTimeout(timer.current); };
  const name = profile.trim() || 'default';
  const why = (err: any) => `refused · ${err?.body?.error || refusalReason(err, 'the Nous sign-in is not available')}`;
  const load = () => apiGet<Nous>(`/api/oauth/nous/status?profile=${encodeURIComponent(name)}`, { admin: true })
    .then(setState).catch((err) => { setState(null); setMsg(why(err)); });
  // The status of the profile this row opened with; another profile is read when it is asked for.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); return stop; }, []);
  const poll = (current: Login, wait: number, mine: number) => {
    timer.current = window.setTimeout(() => {
      apiPost<any>('/api/oauth/nous/poll', { profile: name, login_id: current.login_id }, { admin: true })
        .then((r) => {
          if (mine !== waiting.current) return;
          if (r?.state === 'complete') { setLogin(null); setMsg('Signed in to Nous.'); void load(); }
          else if (r?.state === 'expired') { setLogin(null); setMsg('The code expired. Connect again.'); }
          else poll(current, Math.min(60, Math.max(1, Number(r?.retry_after) || 5)), mine);
        })
        .catch((err) => { if (mine === waiting.current) { setLogin(null); setMsg(why(err)); } });
    }, wait * 1000);
  };
  const connect = () => {
    stop();
    const mine = waiting.current;
    setBusy(true); setMsg('');
    apiPost<Login>('/api/oauth/nous/login', { profile: name }, { admin: true })
      .then((r) => { if (mine === waiting.current) { setLogin(r); poll(r, 5, mine); } })
      .catch((err) => setMsg(why(err)))
      .finally(() => setBusy(false));
  };
  const cancel = () => { stop(); setLogin(null); };
  const disconnect = () => {
    setBusy(true); setMsg('');
    return apiPost('/api/oauth/nous/logout', { profile: name }, { admin: true })
      .then((r: any) => {
        cancel();
        setMsg(r?.withdrawn ? `Disconnected, and chats do not use it any more. At the portal: ${r.withdrawn.portal}`
          : 'Disconnected here. Nous keeps its own list of signed-in devices.');
        onChanged();
        return load();
      })
      .catch((err) => setMsg(why(err)))
      .finally(() => setBusy(false));
  };
  const url = login && pageUrl(login.verification_uri_complete || login.verification_uri);
  return (
    <li aria-label="Nous Portal" style={row}>
      <div style={head}>
        <span>Nous Portal</span><Tag>account</Tag>
        <Tag c={state?.usable ? 'var(--green)' : state?.authenticated ? 'var(--amber)' : 'var(--ink-2)'}>
          {state?.usable ? 'connected' : state?.authenticated ? 'sign in again' : state ? 'not connected' : 'not known'}</Tag>
        <span style={{ color: 'var(--ink-2)' }}>reads images with Nous, once you choose it for that</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, alignItems: 'center' }}>
          <label htmlFor="nous-sign-in-profile" style={small}>Nous profile</label>
          <input id="nous-sign-in-profile" value={profile} disabled={!!login}
            onChange={(ev) => setProfile(ev.target.value)} onBlur={() => void load()} style={{ ...inpS, width: 90 }} />
          {!state?.usable && !login && !missing(app) && <button className="tool-btn" disabled={busy} aria-label="connect Nous Portal" onClick={connect}>connect</button>}
          {state?.authenticated && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="disconnect" ariaLabel="disconnect Nous Portal"
            busy={busy} armedLabel="yes, disconnect" prompt="Nerva forgets this sign-in." onConfirm={disconnect} />}
        </span>
      </div>
      {login && <div style={{ ...small, marginTop: 4 }}>
        Enter the code <span style={mono}>{login.user_code}</span> on the Nous page. This row changes by itself when you are done.{' '}
        {url && <a href={url} target="_blank" rel="noopener noreferrer">open the Nous page</a>}
        <button className="tool-btn" style={{ marginLeft: 8 }} onClick={cancel}>stop waiting</button>
      </div>}
      {app && !state?.authenticated && !login && <AppForm id="nous" account="nous" app={app} onChanged={onChanged} />}
      {msg && <div role="status" style={{ ...small, marginTop: 4 }}>{msg}</div>}
    </li>
  );
}

/** The account rows of the list that fit *q*; they read their own status. */
export function AccountRows({ q, apps = {}, onChanged }: { q: string; apps?: AccountApps; onChanged: () => void }) {
  const { d, reload: read } = useApi('/api/oauth/status', true, true);
  const reload = () => { read(); onChanged(); };
  const states = (d || {}) as Record<string, Service>;
  return <>
    {SERVICES.filter((s) => matches(s.words, q)).map((s) => (
      <ServiceRow key={s.id} service={s} poll={read} reload={reload} appId={s.id === 'spotify' ? 'spotify' : 'google'}
        app={apps[s.id === 'spotify' ? 'spotify' : 'google']}
        state={typeof states[s.id]?.connected === 'boolean' ? states[s.id] : undefined} />
    ))}
    {matches(NOUS_WORDS, q) && <NousRow app={apps.nous} onChanged={onChanged} />}
  </>;
}
