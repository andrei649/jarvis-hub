import React, { useState } from 'react';
import { apiDelete, apiPost, apiPut } from '../api/client';
import { mono } from '../panel-kit';
import { LABEL } from '../theme/type';

// H496 — guest turns use none of the owner's credentials unless the owner shares one
// integration here. Each share is recorded (who, when) and written to the audit log. One guest
// can also have a key of its own: it is entered here, never shown again, and only that guest's
// turns are sent with it.
const KIND_LABELS = {
  provider: 'cloud model provider',
  mcp: 'MCP server',
  web_search: 'web search backend',
  skill: 'skill setup values',
  secret: 'secret handle',
};

export function CredentialShares({ value, reload }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [kind, setKind] = useState('mcp');
  const [name, setName] = useState('');
  if (!value) return null;
  const shares = Array.isArray(value.shares) ? value.shares : [];
  const post = async (integration: string, shared: boolean) => {
    setBusy(true);
    setError('');
    try {
      const result = await apiPost<{ shared: boolean }>('/api/security/credential-shares',
        { integration, shared }, { admin: true });
      if (result?.shared !== shared) throw new Error('The share was not recorded.');
      setName('');
      await reload();
    } catch (err) {
      setError(typeof err?.body?.error === 'string' ? err.body.error
        : err?.message || 'The share could not be changed.');
    } finally {
      setBusy(false);
    }
  };
  return <section aria-label="Credentials shared with guests" style={{ marginTop: 12 }}>
    <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>credentials shared with guests</div>
    <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
      Guests (household tokens, paired chat senders, other API keys) use none of your
      credentials. Share one integration only when guests should spend it.
    </p>
    {value.error && <div role="alert" style={{ color: 'var(--amber)' }}>{value.error}</div>}
    {shares.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)' }}>Nothing is shared.</div>}
    {shares.map(row => <div key={row.integration} style={{ padding: '6px 0', borderBottom: '1px solid var(--panel-line)' }}>
      <span style={mono}>{row.integration}</span>
      {row.note && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}> · {row.note}</span>}
      <button className="tool-btn" style={{ marginLeft: 8 }} disabled={busy}
        aria-label={`Stop sharing ${row.integration}`} onClick={() => post(row.integration, false)}>
        stop sharing
      </button>
    </div>)}
    <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
      <select aria-label="Credential kind" value={kind} onChange={e => setKind(e.target.value)} disabled={busy}>
        {Object.entries(KIND_LABELS).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>
      <input aria-label="Integration name" value={name} placeholder="name" maxLength={128}
        onChange={e => setName(e.target.value)} disabled={busy} />
      <button className="tool-btn" disabled={busy || !name.trim()}
        onClick={() => post(`${kind}:${name.trim()}`, true)}>share with guests</button>
    </div>
    {error && <div role="alert" style={{ color: 'var(--red)', marginTop: 6 }}>{error}</div>}
    {value.guest_keys && <GuestKeys value={value.guest_keys} reload={reload} />}
  </section>;
}

const GUEST_KEYS = '/api/security/guest-credentials';

function GuestKeys({ value, reload }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [integration, setIntegration] = useState('');
  const [guest, setGuest] = useState('');
  const [key, setKey] = useState('');
  // The words of a consent the hub asks for before it keeps this provider's key.
  const [consent, setConsent] = useState('');
  const held = Array.isArray(value.held) ? value.held : [];
  const ownable = Array.isArray(value.ownable) ? value.ownable : [];
  const chosen = integration || ownable[0]?.integration || '';
  const change = async (send: () => Promise<{ held: boolean }>, expected: boolean) => {
    setBusy(true);
    setError('');
    try {
      const result = await send();
      if (result?.held !== expected) throw new Error('The change was not recorded.');
      setKey('');
      setConsent('');
      await reload();
    } catch (err) {
      if (Array.isArray(err?.body?.needs) && err.body.needs.includes('acknowledge_training')) setConsent(err.body.detail);
      else setError(typeof err?.body?.detail === 'string' ? err.body.detail
        : err?.message || 'The key could not be changed.');
    } finally {
      setBusy(false);
    }
  };
  const save = (acknowledged: boolean) => change(() => apiPut(GUEST_KEYS, {
    integration: chosen, guest: guest.trim(), value: key.trim(),
    ...(acknowledged && { acknowledge_training: true }) }, { admin: true }), true);
  const remove = row => change(() => apiDelete(`${GUEST_KEYS}?${new URLSearchParams({
    integration: row.integration, guest: row.guest })}`, { admin: true }), false);
  const edit = (set) => (e) => { set(e.target.value); setConsent(''); };
  return <section aria-label="Guests' own keys" style={{ marginTop: 12 }}>
    <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)' }}>guests' own keys</div>
    <p style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
      A guest with a key of its own is answered on that account, not on yours, whenever Nerva
      would use that provider for its message. Name the guest as /whoami shows it to them, for
      example telegram:7. The key is not shown again.
    </p>
    {value.error && <div role="alert" style={{ color: 'var(--amber)' }}>{value.error}</div>}
    {held.length === 0 && !value.error && <div style={{ fontSize: 'var(--n-fs-meta)' }}>No guest has a key.</div>}
    {held.map(row => <div key={`${row.integration}@${row.guest}`} style={{ padding: '6px 0', borderBottom: '1px solid var(--panel-line)' }}>
      <span style={mono}>{row.guest}</span> · <span style={mono}>{row.integration}</span>
      <button className="tool-btn" style={{ marginLeft: 8 }} disabled={busy}
        aria-label={`Remove the ${row.integration} key of ${row.guest}`} onClick={() => remove(row)}>
        remove key
      </button>
    </div>)}
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
      <select aria-label="Key for" value={chosen} onChange={edit(setIntegration)} disabled={busy}>
        {ownable.map(row => <option key={row.integration} value={row.integration}>
          {row.display} ({row.integration.split(':')[0] === 'web_search' ? 'web search' : 'provider'})</option>)}
      </select>
      <input aria-label="Guest" value={guest} placeholder="telegram:7" maxLength={200}
        onChange={edit(setGuest)} disabled={busy} />
      <input aria-label="The guest's key" type="password" autoComplete="off" value={key} placeholder="key"
        maxLength={4096} onChange={edit(setKey)} disabled={busy} />
      <button className="tool-btn" disabled={busy || !chosen || !guest.trim() || !key.trim()}
        onClick={() => save(false)}>save key</button>
    </div>
    {consent && <div role="alert" style={{ color: 'var(--amber)', marginTop: 6 }}>
      {consent} <button className="tool-btn" disabled={busy} onClick={() => save(true)}>I know, save it</button>
    </div>}
    {error && <div role="alert" style={{ color: 'var(--red)', marginTop: 6 }}>{error}</div>}
  </section>;
}
