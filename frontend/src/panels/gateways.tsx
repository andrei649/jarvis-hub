/* H175, H176 — Settings → Gateways: add, test, choose, open, start and update other Nerva hubs.

   The list and the access keys live on the hub that serves this page
   (agents/core/routers/gateways.py); these calls always go there, also from a window that is
   open on a gateway. An access key is typed once and never comes back: the list only says that
   one is saved. */
import React, { useEffect, useState } from 'react';
import { appUrl } from '../base-path';
import { DECISIONS_CARD_PARAM, DECISIONS_PATH } from '../docket/links';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { fmt, langOf, pick, plural } from '../frame/strings';
import { currentGateway, forgetGateway, LOCAL, openGateway } from '../gateway';
import { gatewayMessage, GATEWAY_STRINGS } from '../gateway-strings';
import { Card, inpS, note, Tag } from '../panel-kit';
import { MONO } from '../theme/type';
import { PlanView, UpdateAll, UpdateState, useUpdates, type Plan, type Update } from './gateway-updates';

const BASE = '/api/gateways';
const ADMIN = { admin: true };

type Kind = 'local' | 'remote' | 'ssh';
type Leg = { name: 'reach' | 'sign_in'; ok: boolean; code: string; message: string };
type Ssh = { host: string; user: string; port: number; hub_port: number; identity_file: string; host_key: string;
  hub_dir?: string; profile?: string };
type SshHost = { name: string; host: string; user: string; port: number; identity_file: string; usable: boolean };
type Gateway = {
  id: string; kind: Kind; label: string; built_in: boolean; address: string; tested: boolean; can_be_primary: boolean;
  revision?: number; token_set?: boolean; header_names?: string[]; url?: string; ssh?: Ssh;
  test?: { ok: boolean; legs: Leg[] } | null;
};
type Listing = {
  gateways: Gateway[]; primary: string; launch_mode: 'primary' | 'last_used'; last_used: string; damaged: boolean;
  quarantined: { label: string; reason: string }[];
};
type Form = {
  editing: Gateway | null; kind: Kind; label: string; url: string;
  host: string; user: string; port: string; hubPort: string; keyFile: string; hostKey: string;
  hubDir: string; profile: string;
  token: string; clearToken: boolean; headers: { name: string; value: string; kept: boolean }[];
};

const EMPTY: Form = { editing: null, kind: 'remote', label: '', url: '', host: '', user: '', port: '22', hubPort: '8080',
  keyFile: '', hostKey: '', hubDir: '', profile: '', token: '', clearToken: false, headers: [] };

function formOf(g: Gateway): Form {
  return { ...EMPTY, editing: g, kind: g.kind, label: g.label, url: g.url || '',
    host: g.ssh?.host || '', user: g.ssh?.user || '', port: String(g.ssh?.port ?? 22), hubPort: String(g.ssh?.hub_port ?? 8080),
    keyFile: g.ssh?.identity_file || '', hostKey: g.ssh?.host_key || '',
    hubDir: g.ssh?.hub_dir || '', profile: g.ssh?.profile || '',
    headers: (g.header_names || []).map((name) => ({ name, value: '', kept: true })) };
}

function bodyOf(f: Form): Record<string, unknown> {
  const address = f.kind === 'ssh'
    ? { ssh: { host: f.host.trim(), user: f.user.trim(), port: Number(f.port), hub_port: Number(f.hubPort),
        identity_file: f.keyFile.trim(), host_key: f.hostKey.trim(),
        ...(f.hubDir.trim() ? { hub_dir: f.hubDir.trim() } : {}), ...(f.profile.trim() ? { profile: f.profile.trim() } : {}) } }
    : { url: f.url.trim() };
  const token = f.token.trim() ? { token: f.token.trim() } : f.clearToken ? { token: '' } : {};
  const headers = f.headers.filter((h) => h.name.trim())
    .map((h) => ({ name: h.name.trim(), ...(h.value ? { value: h.value } : {}) }));
  return f.editing
    ? { expected_revision: f.editing.revision, label: f.label.trim(), ...address, ...token, headers }
    : { kind: f.kind, label: f.label.trim(), ...address, ...token, headers };
}

const stack: React.CSSProperties = { display: 'grid', gap: 'var(--n-s-1)', marginBottom: 'var(--n-s-2)' };
const wrap: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', gap: 'var(--n-s-2)', alignItems: 'center' };

export function GatewaysPanel() {
  const lang = langOf(document.documentElement.lang);
  const s = pick(GATEWAY_STRINGS, lang);
  const [list, setList] = useState<Listing | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [legs, setLegs] = useState<Record<string, Leg[]>>({});
  const [busy, setBusy] = useState('');
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const [plans, setPlans] = useState<Record<string, Plan | undefined>>({});
  const [sshHosts, setSshHosts] = useState<SshHost[]>([]);
  const { updates, look } = useUpdates();
  const here = currentGateway()?.id || LOCAL;

  const refused = (err: unknown) => {
    const { status, body } = err as { status?: number; body?: { error?: string; message?: string } };
    setSaid({ bad: true, text: gatewayMessage(s, { code: body?.error || String(status || 'offline'), message: body?.message || '' }) });
  };
  const load = () => apiGet<Listing>(BASE, ADMIN).then(setList);
  useEffect(() => { load().catch(refused); }, []);   // eslint-disable-line react-hooks/exhaustive-deps

  // Asked once, when the SSH form is first shown; it reads this hub's own ~/.ssh/config.
  const sshForm = form?.kind === 'ssh' && !form.editing;
  useEffect(() => {
    if (sshForm) apiGet<{ hosts?: SshHost[] }>('/api/gateways/ssh-hosts', ADMIN).then((r) => setSshHosts(r.hosts || [])).catch(() => {});
  }, [sshForm]);

  const run = async (name: string, work: () => Promise<string | void>) => {
    setBusy(name); setSaid(null);
    try { const text = await work(); if (text) setSaid({ bad: false, text }); }
    catch (err) { refused(err); await load().catch(() => {}); }
    finally { setBusy(''); }
  };

  const path = (id: string) => `${BASE}/${encodeURIComponent(id)}`;
  const test = (g: Gateway) => run('test:' + g.id, async () => {
    setLegs((now) => ({ ...now, [g.id]: [] }));
    const result = await apiPost<{ legs: Leg[] }>(`/api/gateways/${encodeURIComponent(g.id)}/test`, {}, ADMIN);
    setLegs((now) => ({ ...now, [g.id]: result.legs }));
    await load();
  });
  const start = (g: Gateway) => run('start:' + g.id, async () => {
    const result = await apiPost<{ state: string; legs: Leg[] }>(`/api/gateways/${encodeURIComponent(g.id)}/start`, {}, ADMIN);
    setLegs((now) => ({ ...now, [g.id]: result.legs }));
    await load();
    return result.state === 'started' ? s.startedThere : s.alreadyRunning;
  });
  const check = (g: Gateway) => run('check:' + g.id, async () => {
    setPlans((now) => ({ ...now, [g.id]: undefined }));
    const { plan } = await apiPost<{ plan: Plan }>(`/api/gateways/${encodeURIComponent(g.id)}/update/check`, {}, ADMIN);
    setPlans((now) => ({ ...now, [g.id]: plan }));
  });
  const closePlan = (g: Gateway) => setPlans((now) => ({ ...now, [g.id]: undefined }));
  const askUpdate = (g: Gateway, plan: Plan) => run('update:' + g.id, async () => {
    closePlan(g);   // what was shown is asked for once; another look shows it anew
    await apiPost(`/api/gateways/${encodeURIComponent(g.id)}/update`, { to: plan.to }, ADMIN);
    await look();
  });
  const lookAgain = (g: Gateway) => run('look:' + g.id, async () => {
    await apiPost(`/api/gateways/${encodeURIComponent(g.id)}/update/follow`, {}, ADMIN);
    await look();
  });
  const approvals = (g: Gateway, update: Update) => run('open', async () => {
    await apiPost(path(g.id) + '/use', {}, ADMIN);
    window.history.pushState(null, '', appUrl(`${DECISIONS_PATH}?${DECISIONS_CARD_PARAM}=${update.task_id}`));
    openGateway({ id: g.id, label: g.label });
  });
  const open = (g: Gateway) => run('open', async () => {
    await apiPost(path(g.id) + '/use', {}, ADMIN);
    openGateway({ id: g.id, label: g.built_in ? '' : g.label });
  });
  const makePrimary = (g: Gateway) => run('primary', async () => {
    setList(await apiPost<Listing>(`/api/gateways/${encodeURIComponent(g.id)}/primary`, {}, ADMIN));
  });
  const remove = (g: Gateway) => run('remove', async () => {
    const next = await apiDelete<Listing>(path(g.id), ADMIN);
    forgetGateway(g.id);
    if (here === g.id) { openGateway({ id: LOCAL, label: '' }); return; }
    setList(next);
    return s.removed;
  });
  const save = () => run('save', async () => {
    if (!form) return;
    const body = bodyOf(form);
    const { gateway } = form.editing
      ? await apiPut<{ gateway: Gateway }>(path(form.editing.id), body, ADMIN)
      : await apiPost<{ gateway: Gateway }>(BASE, body, ADMIN);
    setForm(null);   // the typed key and header values go with it
    setLegs((now) => ({ ...now, [gateway.id]: [] }));
    await load();
    return gateway.tested ? s.renamed : s.savedNote;
  });

  const kinds: Record<Kind, [string, string]> = {
    local: [s.kindLocal, s.kindLocalNote], remote: [s.kindRemote, s.kindRemoteNote], ssh: [s.kindSsh, s.kindSshNote] };
  const set = (change: Partial<Form>) => setForm((now) => (now ? { ...now, ...change } : now));
  const setHeader = (index: number, change: Partial<Form['headers'][number]>) => setForm((now) => (now
    ? { ...now, headers: now.headers.map((h, i) => (i === index ? { ...h, ...change } : h)) } : now));
  const field = (label: string, value: string, change: (value: string) => void, extra: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <label style={stack}>{label}
      <input style={inpS} value={value} onChange={(ev) => change(ev.target.value)} autoComplete="off" spellCheck={false} {...extra} />
    </label>);
  // A new address does not inherit the old one's key and header values.
  const target = (f: Form) => JSON.stringify(f.kind === 'ssh' ? [f.host, f.user, f.port, f.hubPort] : f.url);
  const moved = !!form?.editing && target(form) !== target(formOf(form.editing));
  const others = (list?.gateways.length || 1) - 1;

  return (
    <Card title={s.title} live={list ? 'live' : undefined} sub={list ? plural(lang, s.saved, others) : undefined}
      onReload={() => { load().catch(refused); }}>
      <p style={note}>{s.intro}</p>
      {list?.damaged && <p role="alert">{s.damaged}</p>}
      {list?.quarantined.map((item, index) => (
        <p key={index} role="note">{fmt(s.quarantined, { name: item.label || s.unnamed, reason: item.reason })}</p>))}

      {list?.gateways.map((g) => {
        const name = g.built_in ? s.thisHub : g.label;
        const shown = legs[g.id]?.length ? legs[g.id] : g.test && !g.test.ok ? g.test.legs : [];
        return (
          <section key={g.id} aria-label={name} style={{ padding: 'var(--n-s-3) 0', borderTop: '1px solid var(--n-rule-2)' }}>
            <div style={wrap}>
              <strong>{name}</strong>
              {!g.built_in && <Tag>{kinds[g.kind][0]}</Tag>}
              {list.primary === g.id && <Tag c="var(--n-ok)">{s.primary}</Tag>}
              {here === g.id && <Tag c="var(--n-info)">{s.here}</Tag>}
              {!g.built_in && (g.tested ? <Tag c="var(--n-ok)">{s.testPassed}</Tag>
                : g.test ? <Tag c="var(--n-bad)">{s.testFailed}</Tag> : <Tag c="var(--n-warn)">{s.untested}</Tag>)}
            </div>
            <div style={note}>{g.built_in ? s.thisHubNote : <span style={MONO}>{g.address}</span>}</div>
            {list.primary === g.id && !g.tested && list.launch_mode === 'primary' && <div style={note}>{s.primaryWaits}</div>}
            {shown.length > 0 && <ul aria-live="polite" style={{ ...note, margin: 'var(--n-s-1) 0', paddingLeft: 'var(--n-s-4)' }}>
              {shown.map((leg) => (
                <li key={leg.name}>
                  {leg.name === 'reach' ? s.legReach : s.legSignIn}: <strong>{leg.ok ? s.passed : s.failed}</strong>.{' '}
                  {leg.ok ? (leg.name === 'reach' ? s.m_reach : s.m_sign_in) : gatewayMessage(s, leg)}
                </li>))}
            </ul>}
            {updates[g.id] && <UpdateState update={updates[g.id]} s={s} busy={!!busy} name={name}
              onApprovals={() => { void approvals(g, updates[g.id]); }} onLook={() => { void lookAgain(g); }} />}
            {plans[g.id] && <PlanView plan={plans[g.id]!} s={s} busy={!!busy} name={name}
              onAsk={() => { void askUpdate(g, plans[g.id]!); }} onClose={() => closePlan(g)} />}
            <div style={{ ...wrap, marginTop: 'var(--n-s-2)' }}>
              <button type="button" className="tool-btn" disabled={!!busy} onClick={() => { void test(g); }}
                aria-label={`${s.test}: ${name}`}>{busy === 'test:' + g.id ? s.testing : s.test}</button>
              {!!g.ssh?.hub_dir && <button type="button" className="tool-btn" disabled={!!busy} title={s.startHint}
                aria-label={`${s.start}: ${name}`} onClick={() => { void start(g); }}>{busy === 'start:' + g.id ? s.starting : s.start}</button>}
              {!g.built_in && <button type="button" className="tool-btn" disabled={!!busy || !g.tested}
                title={g.tested ? undefined : s.needsTest} aria-label={`${s.checkUpdate}: ${name}`}
                onClick={() => { void check(g); }}>{busy === 'check:' + g.id ? s.checking : s.checkUpdate}</button>}
              {here !== g.id && <button type="button" className="tool-btn" disabled={!!busy || !g.tested}
                title={g.tested ? s.openHint : s.needsTest} aria-label={`${s.open}: ${name}`}
                onClick={() => { void open(g); }}>{s.open}</button>}
              {list.primary !== g.id && <button type="button" className="tool-btn" disabled={!!busy || !g.can_be_primary}
                title={g.can_be_primary ? undefined : s.needsTest} aria-label={`${s.makePrimary}: ${name}`}
                onClick={() => { void makePrimary(g); }}>{s.makePrimary}</button>}
              {!g.built_in && <button type="button" className="tool-btn" disabled={!!busy} aria-label={`${s.edit}: ${name}`}
                onClick={() => { setSaid(null); setForm(formOf(g)); }}>{s.edit}</button>}
              {!g.built_in && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={s.remove} ariaLabel={`${s.remove}: ${name}`}
                armedLabel={s.confirmRemove} cancelLabel={s.cancel} disabled={!!busy} onConfirm={() => remove(g)} />}
            </div>
          </section>);
      })}

      {others > 0 && <UpdateAll s={s} run={run} busy={busy} after={look} />}

      {list && <fieldset style={{ border: 0, padding: 0, margin: 'var(--n-s-3) 0' }}>
        <legend>{s.launch}</legend>
        {(['primary', 'last_used'] as const).map((mode) => (
          <label key={mode} style={{ marginRight: 'var(--n-s-4)' }}>
            <input type="radio" name="gateway-launch" checked={list.launch_mode === mode} disabled={!!busy}
              onChange={() => { void run('launch', async () => {
                setList(await apiPut<Listing>(BASE + '/launch', { launch_mode: mode }, ADMIN)); }); }} />{' '}
            {mode === 'primary' ? s.launchPrimary : s.launchLast}
          </label>))}
      </fieldset>}

      {list && !form && <button type="button" className="tool-btn" onClick={() => { setSaid(null); setForm(EMPTY); }}>{s.add}</button>}
      {form && <form aria-label={form.editing ? fmt(s.editTitle, { name: form.editing.label }) : s.add}
        onSubmit={(ev) => { ev.preventDefault(); void save(); }} style={{ borderTop: '1px solid var(--n-rule-2)', paddingTop: 'var(--n-s-3)' }}>
        <h4>{form.editing ? fmt(s.editTitle, { name: form.editing.label }) : s.add}</h4>
        {!form.editing && <fieldset style={{ ...wrap, alignItems: 'stretch', border: 0, padding: 0, marginBottom: 'var(--n-s-3)' }}>
          <legend>{s.where}</legend>
          {(['remote', 'ssh', 'local'] as const).map((kind) => (
            <label key={kind} style={{ flex: '1 1 160px', padding: 'var(--n-s-2)', borderRadius: 'var(--n-r-1)',
              border: `1px solid var(${form.kind === kind ? '--n-text' : '--n-rule-field'})` }}>
              <input type="radio" name="gateway-kind" checked={form.kind === kind} onChange={() => set({ kind })} />{' '}
              <strong>{kinds[kind][0]}</strong><div style={note}>{kinds[kind][1]}</div>
            </label>))}
        </fieldset>}
        {field(s.name, form.label, (label) => set({ label }), { required: true, maxLength: 64 })}
        {form.kind !== 'ssh' ? field(s.address, form.url, (url) => set({ url }), { required: true, inputMode: 'url',
          placeholder: form.kind === 'local' ? 'http://127.0.0.1:8081' : 'https://nerva.example.net' }) : <>
          {sshForm && sshHosts.length > 0 && <label style={stack}>{s.sshHosts}
            <select style={inpS} value="" onChange={(ev) => {
              const found = sshHosts.find((h) => h.name === ev.target.value);
              if (found) set({ host: found.host, user: found.user || form.user, port: String(found.port), keyFile: found.identity_file,
                label: form.label || found.name });
            }}>
              <option value="">{s.sshHostsPick}</option>
              {sshHosts.map((h) => <option key={h.name} value={h.name} disabled={!h.usable}>
                {h.usable ? h.name : fmt(s.sshHostsVia, { name: h.name })}</option>)}
            </select>
          </label>}
          {field(s.host, form.host, (host) => set({ host }), { required: true })}
          {field(s.user, form.user, (user) => set({ user }), { required: true })}
          {field(s.port, form.port, (port) => set({ port }), { required: true, type: 'number', min: 1, max: 65535 })}
          {field(s.hubPort, form.hubPort, (hubPort) => set({ hubPort }), { required: true, type: 'number', min: 1, max: 65535 })}
          {field(s.keyFile, form.keyFile, (keyFile) => set({ keyFile }), { placeholder: '~/.ssh/id_ed25519' })}
          {field(s.hostKey, form.hostKey, (hostKey) => set({ hostKey }), { placeholder: 'ssh-ed25519 AAAA…' })}
          <p style={note}>{s.hostKeyNote}</p>
          {field(s.hubDir, form.hubDir, (hubDir) => set({ hubDir }), { placeholder: '~/nerva', maxLength: 1024 })}
          {field(s.profile, form.profile, (profile) => set({ profile }), { maxLength: 64 })}
          <p style={note}>{s.hubDirNote}</p>
        </>}
        {field(s.access, form.token, (token) => set({ token, clearToken: false }), { type: 'password', autoComplete: 'new-password',
          placeholder: form.editing?.token_set && !moved ? s.accessKept : undefined })}
        <p style={note}>{s.accessNote}</p>
        {form.editing?.token_set && !moved && <label style={{ display: 'block', marginBottom: 'var(--n-s-2)' }}>
          <input type="checkbox" checked={form.clearToken} onChange={(ev) => set({ clearToken: ev.target.checked, token: '' })} /> {s.accessClear}
        </label>}
        <fieldset style={{ border: 0, padding: 0, marginBottom: 'var(--n-s-3)' }}>
          <legend>{s.headers}</legend>
          <p style={note}>{s.headersNote}</p>
          {form.headers.map((header, index) => (
            <div key={index} style={{ ...wrap, marginBottom: 'var(--n-s-1)' }}>
              <input style={inpS} aria-label={`${s.headerName} ${index + 1}`} placeholder={s.headerName} value={header.name} autoComplete="off"
                onChange={(ev) => setHeader(index, { name: ev.target.value, kept: false })} />
              <input style={inpS} aria-label={`${s.headerValue} ${index + 1}`} type="password" autoComplete="new-password"
                placeholder={header.kept && !moved ? s.keptValue : s.headerValue} value={header.value} required={!header.kept || moved}
                onChange={(ev) => setHeader(index, { value: ev.target.value })} />
              <button type="button" className="tool-btn" aria-label={fmt(s.headerRemove, { n: index + 1 })}
                onClick={() => set({ headers: form.headers.filter((_, i) => i !== index) })}><span aria-hidden="true">×</span></button>
            </div>))}
          <button type="button" className="tool-btn" disabled={form.headers.length >= 8}
            onClick={() => set({ headers: [...form.headers, { name: '', value: '', kept: false }] })}>{s.headerAdd}</button>
        </fieldset>
        {form.editing && <p style={note}>{s.moveNote}</p>}
        <div style={wrap}>
          <button type="submit" className="tool-btn" disabled={!!busy}>{s.save}</button>
          <button type="button" className="tool-btn" onClick={() => setForm(null)}>{s.cancel}</button>
        </div>
      </form>}
      {said && <p role={said.bad ? 'alert' : 'status'}>{said.text}</p>}
    </Card>);
}
