import React, { useEffect, useState } from 'react';
import { say } from '../romanian/words';
import { apiDelete, apiDeleteBody, apiGet, apiPost, apiPut } from '../api/client';
import { Card } from '../panel-kit';

const BASE = '/api/admin/llm/custom-endpoints';

type Options = { extra_headers: string[]; extra_body: string[];
  input_usd_per_mtok: number | null; output_usd_per_mtok: number | null };
type Endpoint = {
  key: string; identity: string; name: string; host: string; model: string;
  auth_type: string; data_policy: string; destination_class: string;
  revision: number; active: boolean; credential_configured: boolean;
  credential_generation: number; options?: Options;
};
type Catalog = { endpoints: Endpoint[]; choice_epoch: number; active: string | null;
  legacy_recovery_candidate: string | null; unavailable: boolean };

function refusal(err: unknown): string {
  if (err instanceof OptionError) return `not sent · ${err.message}`;
  const response = err as { status?: number; body?: { error?: string; needs?: string[]; field?: string; reason?: string } };
  const { field, reason } = response.body || {};
  const needs = response.body?.needs;
  return `refused · HTTP ${response.status || 'error'} · ${response.body?.error || 'request failed'}` +
    (Array.isArray(needs) && needs.length ? ` · needs ${needs.join(', ')}` : '') +
    (field && reason ? ` · ${field.replace(/_/g, ' ')}: ${reason.replace(/_/g, ' ')}` : '');
}

class OptionError extends Error {}
type Draft = { headers: string; body: string; input: string; output: string };
const EMPTY: Draft = { headers: '', body: '', input: '', output: '' };

/** The options a draft names; the hub validates every value. */
function optionsOf(draft: Draft): Record<string, unknown> {
  const options: Record<string, unknown> = {};
  const lines = draft.headers.split('\n').filter((line) => line.trim());
  const seen = new Set<string>();
  if (lines.length) options.extra_headers = Object.fromEntries(lines.map((line) => {
    const colon = line.indexOf(':');
    if (colon < 1) throw new OptionError('each header line needs "Name: value"');
    const name = line.slice(0, colon).trim();
    if (seen.has(name.toLowerCase())) throw new OptionError('a header name is given twice');
    seen.add(name.toLowerCase());
    return [name, line.slice(colon + 1).trim()];
  }));
  if (draft.body.trim()) {
    try { options.extra_body = JSON.parse(draft.body); }
    catch { throw new OptionError('extra body is not valid JSON'); }
  }
  if (draft.input.trim()) options.input_usd_per_mtok = Number(draft.input);
  if (draft.output.trim()) options.output_usd_per_mtok = Number(draft.output);
  return options;
}

function OptionFields({ scope, draft, onChange }:
  { scope: string; draft: Draft; onChange: (next: Draft) => void }) {
  const set = (field: keyof Draft) => (event: { target: { value: string } }) =>
    onChange({ ...draft, [field]: event.target.value });
  return <>
    <label>Extra headers, one per line <textarea aria-label={`extra headers ${scope}`} rows={2}
      placeholder="X-Title: home hub" value={draft.headers} onChange={set('headers')} /></label>
    <label>Extra body as JSON <textarea aria-label={`extra body ${scope}`} rows={2}
      placeholder='{"top_p": 0.9}' value={draft.body} onChange={set('body')} /></label>
    <label>Your price, USD per million input tokens <input type="number" min="0" step="any"
      aria-label={`input price ${scope}`} value={draft.input} onChange={set('input')} /></label>
    <label>Your price, USD per million output tokens <input type="number" min="0" step="any"
      aria-label={`output price ${scope}`} value={draft.output} onChange={set('output')} /></label>
  </>;
}

function optionsText(options?: Options): string {
  if (!options) return '';
  const parts = [
    options.extra_headers.length ? `headers ${options.extra_headers.join(', ')}` : '',
    options.extra_body.length ? `body ${options.extra_body.join(', ')}` : '',
    options.input_usd_per_mtok === null ? 'price not set, cost shows as unknown'
      : `your price $${options.input_usd_per_mtok} in / $${options.output_usd_per_mtok} out per million tokens`,
  ];
  return parts.filter(Boolean).join(' · ');
}

/** *onChanged*: the page around this panel shows which endpoint is in use. */
export function CustomEndpointsPanel({ onChanged }: { onChanged?: () => void } = {}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [form, setForm] = useState({ key: '', name: '', base_url: '', model: '',
    auth_type: 'none', data_policy: 'unknown', grant_destination: false });
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [optionsFor, setOptionsFor] = useState('');
  const [optionsDraft, setOptionsDraft] = useState<Draft>(EMPTY);
  const [secret, setSecret] = useState('');
  const [secretFor, setSecretFor] = useState('');
  const [ackPrice, setAckPrice] = useState(false);
  const [ackPolicy, setAckPolicy] = useState(false);
  const [grantActive, setGrantActive] = useState(false);

  const reload = async () => {
    const next = await apiGet<Catalog>(BASE, { admin: true });
    setCatalog(next);
  };
  useEffect(() => { void reload().catch((err) => setMessage(refusal(err))); }, []);

  const run = async (operation: () => Promise<unknown>,
    successful: string | ((result: unknown) => string), credential = false) => {
    setBusy(true); setMessage('');
    try {
      const result = await operation();
      if (credential) setSecret('');
      await reload();
      setMessage(typeof successful === 'string' ? successful : successful(result));
      onChanged?.();
    } catch (err) {
      if (credential) setSecret('');
      setMessage(refusal(err) + ' · refresh the list before retrying');
      try { await reload(); } catch { /* keep the refusal visible */ }
    } finally { setBusy(false); }
  };

  const path = (key: string) => `${BASE}/${encodeURIComponent(key)}`;
  return <Card title="NAMED COMPATIBLE ENDPOINTS" live={catalog ? 'live' : undefined}
    sub={catalog?.active || 'no custom endpoint active'}>
    <p>Owner managed OpenAI compatible routes. Creation does not contact the destination. Unknown model price needs an explicit acknowledgment before activation. A reply shows the endpoint that answered; its cost uses only the price you set here, never the model name. With a daily cloud cap, set the price before the first turn (0 for your own server): one call without a price holds all cloud requests until the next UTC day, and a price set afterwards does not release them. Keep keys in Credential: a header or body value that looks like one is refused.</p>
    {catalog?.unavailable && <p role="alert">Endpoint metadata unavailable; use the guarded clear action to recover the active choice.</p>}
    {catalog?.legacy_recovery_candidate && <p role="status">Legacy custom name: candidate {catalog.legacy_recovery_candidate}; owner activation is still required.</p>}
    <button type="button" disabled={busy} onClick={() => void reload().catch((err) => setMessage(refusal(err)))}>Refresh revisions</button>
    <form onSubmit={(event) => { event.preventDefault(); void run(
      async () => {
        const options = optionsOf(draft);
        return apiPost(BASE, Object.keys(options).length ? { ...form, options } : form, { admin: true });
      }, 'Endpoint added; no validation request sent'); }}>
      <h4>Add endpoint</h4>
      {(['key', 'name', 'base_url', 'model'] as const).map((field) => <label key={field}>
        {say(field.replace('_', ' '))} <input aria-label={say(field)} value={form[field]}
          onChange={(event) => setForm({ ...form, [field]: event.target.value })} required />
      </label>)}
      <label>Authentication <select aria-label="auth type" value={form.auth_type}
        onChange={(event) => setForm({ ...form, auth_type: event.target.value })}>
        <option value="none">none</option><option value="bearer">bearer</option><option value="api-key">API key</option>
      </select></label>
      <label>Data policy <select aria-label="data policy" value={form.data_policy}
        onChange={(event) => setForm({ ...form, data_policy: event.target.value })}>
        <option value="unknown">unknown</option><option value="local">local loopback</option>
        <option value="no-training">no training</option><option value="trains-on-inputs">trains on inputs</option>
      </select></label>
      <label><input type="checkbox" checked={form.grant_destination}
        onChange={(event) => setForm({ ...form, grant_destination: event.target.checked })} />
        Grant the exact LAN or public destination</label>
      <OptionFields scope="new endpoint" draft={draft} onChange={setDraft} />
      <button type="submit" disabled={busy}>Add without probing</button>
    </form>
    <label><input type="checkbox" checked={ackPrice} onChange={(event) => setAckPrice(event.target.checked)} />
      I acknowledge unknown model price</label>
    <label><input type="checkbox" checked={ackPolicy} onChange={(event) => setAckPolicy(event.target.checked)} />
      I acknowledge the selected data policy</label>
    <label><input type="checkbox" checked={grantActive} onChange={(event) => setGrantActive(event.target.checked)} />
      Grant this exact LAN or public destination for activation</label>
    {(catalog?.endpoints || []).map((item) => <section key={item.key} aria-label={item.identity}>
      <h4>{item.name} · {item.identity}</h4>
      <p>{item.host} · {item.model} · {item.destination_class} · {item.data_policy} ·
        revision {item.revision} · credential {item.credential_configured ? 'configured' : 'absent'}
        {item.active ? ' · active' : ''}</p>
      {item.options && <p>{optionsText(item.options)}</p>}
      <button disabled={busy || !ackPrice || (item.destination_class !== 'loopback' && !grantActive)} onClick={() => void run(
        () => apiPut(path(item.key) + '/activate', {
          expected_revision: item.revision, expected_choice_epoch: catalog!.choice_epoch,
          acknowledge_unknown_price: ackPrice, acknowledge_data_policy: ackPolicy,
          grant_destination: grantActive,
        }, { admin: true }), `${item.identity} selected`)}>Activate</button>
      <button disabled={busy || !item.active} onClick={() => void run(
        () => apiPost(path(item.key) + '/validate', {}, { admin: true }),
        (result) => (result && typeof result === 'object' && 'ok' in result && result.ok === true)
          ? `${item.identity} validation completed` : `${item.identity} validation failed`)}>
        Validate /models</button>
      <button disabled={busy} onClick={() => {
        const name = window.prompt('New display name', item.name);
        if (name && name !== item.name) void run(() => apiPut(path(item.key),
          { name, expected_revision: item.revision }, { admin: true }), 'Name updated');
      }}>Rename</button>
      <button disabled={busy} onClick={() => void run(() => apiDeleteBody(path(item.key),
        { expected_revision: item.revision }, { admin: true }), 'Endpoint deleted')}>Delete</button>
      <button disabled={busy} onClick={() => {
        setOptionsFor(optionsFor === item.key ? '' : item.key); setOptionsDraft(EMPTY);
      }}>Options</button>
      {optionsFor === item.key && <div>
        <p>Saving replaces every option of this endpoint. Stored values are not shown back. An active endpoint must be activated again.</p>
        <OptionFields scope={item.key} draft={optionsDraft} onChange={setOptionsDraft} />
        <button disabled={busy} onClick={() => void run(async () => {
          await apiPut(path(item.key), { options: optionsOf(optionsDraft),
            expected_revision: item.revision }, { admin: true });
          setOptionsFor('');
        }, 'Options replaced')}>Save options</button>
      </div>}
      <button disabled={busy} onClick={() => { setSecretFor(item.key); setSecret(''); }}>Credential</button>
      {secretFor === item.key && <div>
        <label>Secret (never shown after submit) <input aria-label={`secret for ${item.key}`}
          type="password" autoComplete="off" value={secret}
          onChange={(event) => setSecret(event.target.value)} /></label>
        <button disabled={busy || !secret} onClick={() => void run(
          () => apiPut(path(item.key) + '/credential', { secret }, { admin: true }),
          'Credential stored', true)}>Set or rotate</button>
        <button disabled={busy} onClick={() => void run(
          () => apiDelete(path(item.key) + '/credential', { admin: true }),
          'Credential removed', true)}>Remove credential</button>
      </div>}
    </section>)}
    {catalog?.active && <button disabled={busy} onClick={() => void run(
      () => apiDeleteBody(BASE + '/active', { expected_choice_epoch: catalog.choice_epoch },
        { admin: true }), 'Custom choice cleared')}>Clear active choice</button>}
    {message && <p role="status">{message}</p>}
  </Card>;
}
