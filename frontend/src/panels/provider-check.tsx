/* H380 — does each configured cloud provider accept its key? `POST
   /api/admin/llm/providers/probe` sends one free request with the key (a model list or
   an account read; nothing generated) and answers a verdict per provider; the hub caches it for a
   few minutes, so "check" is cheap and "re-check" (force) is refused while a verdict is
   fresher than its minimum interval. The key and the provider's reply are never shown:
   only the verdict, the HTTP status and how many models the key can see. Nothing is
   probed until the owner asks. H008: the panel asks for the report `nerva doctor
   --providers` prints: one row per key, with what happened and what to do, and every
   provider that has no free check named with the reason. */
import React, { useState } from 'react';
import { Card, Row, Tag, actA, arr, mono, note, refusalReason } from '../panel-kit';

export const PROBE_PATH = '/api/admin/llm/providers/probe';

const LABELS: Record<string, [string, string]> = {
  ok: ['key works', 'var(--green)'],
  // a 404/405: a wrong base URL or no model list, so the key was never looked at
  no_listing: ['key not verified (nothing at this URL)', 'var(--amber)'],
  // the provider answered, but not in a way that proves the key; the row's message says why
  not_proven: ['key not verified', 'var(--amber)'],
  // the provider knows the key, which is limited to other requests (an OpenAI key without Models: Read)
  listing_denied: ['key not verified (it may not list models)', 'var(--amber)'],
  // another row asked about this very key
  same_key: ['same key', 'var(--ink-2)'],
  // a character no request header can carry, so it was not sent
  malformed_key: ['key is not usable', 'var(--red)'],
  not_checkable: ['not checked', 'var(--amber)'],
  // a 401, or a 400 that names a bad key (Gemini, xAI)
  auth_failed: ['key rejected', 'var(--red)'],
  forbidden: ['key forbidden (403)', 'var(--red)'],
  rate_limited: ['rate limited (429)', 'var(--amber)'],
  error: ['provider error', 'var(--red)'],
  unreachable: ['unreachable', 'var(--red)'],
  refused: ['refused by the hub (wrong host protocol)', 'var(--red)'],
  not_configured: ['no key set', 'var(--ink-2)'],
  not_cloud: ['local', 'var(--ink-2)'],
};

const WITHOUT_KEY = ['not_configured', 'no_key_needed'];
/* A row of the report says its state; a plain probe row (an older hub) only its verdict. */
const withoutKey = (row: any) => (row.state ? WITHOUT_KEY.includes(row.state) : row.verdict === 'not_configured');
const failing = (row: any) => (row.state ? row.state === 'failed' : row.verdict !== 'not_configured' && !row.working);
const isModel = (row: any) => !row.table || row.table === 'model';

export function ProviderCheckPanel() {
  const [rows, setRows] = useState<any[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const run = (provider?: string, force = false) => {
    setBusy(true);
    setMsg(null);
    const body: any = { force, report: true };
    if (provider) body.provider = provider;
    actA(PROBE_PATH, body,
      (r: any) => {
        const got = arr(r, 'providers');
        setRows((prev) => {
          if (!provider || !prev) return got;
          // A provider with a rotation pool has one row per key: its rows are replaced together.
          const mine = (row: any) => isModel(row) && row.provider === provider;
          const at = prev.findIndex(mine);
          if (!got.length || at < 0) return prev;
          return [...prev.slice(0, at), ...got, ...prev.slice(at).filter((row) => !mine(row))];
        });
        if (got.some((row: any) => row.throttled)) setMsg('checked moments ago; showing that result');
        setBusy(false);
      },
      (err: any) => { setMsg(`not checked · ${refusalReason(err, String(err?.status || 'error'))}`); setBusy(false); });
  };

  const bad = (rows || []).filter(failing).length;
  const unset = (rows || []).filter(withoutKey);

  const line = (row: any) => {
    const [label, color] = LABELS[row.verdict] || [String(row.verdict || '?'), 'var(--ink-2)'];
    const keyName = row.key_name ? `${row.key_name}${row.key_count > 1 ? ` · key ${row.key_index} of ${row.key_count}` : ''}` : '';
    return (
      <React.Fragment key={`${row.table || 'model'}:${row.provider}:${row.key_index || 1}`}>
        <Row>
          {/* A display name is words; without one the provider is named by its id. */}
          <span style={row.display_name ? note : mono}>{row.display_name || row.provider}</span>
          {keyName ? <span style={mono}>{keyName}</span> : null}
          <Tag c={color}>{label}</Tag>
          {['error', 'auth_failed', 'no_listing'].includes(row.verdict) && row.status_code ? <Tag>HTTP {row.status_code}</Tag> : null}
          {row.models != null && row.working ? <Tag>{row.models} model(s)</Tag> : null}
          {row.cached ? <Tag>cached</Tag> : null}
          {isModel(row) && !withoutKey(row) && !['not_cloud', 'not_checkable', 'same_key'].includes(row.verdict) && (
            <button className="tool-btn" style={{ marginLeft: 'auto' }} disabled={busy}
              aria-label={`re-check ${row.provider}${row.key_count > 1 ? ` (key ${row.key_index})` : ''}`}
              onClick={() => run(row.provider, true)}>re-check</button>
          )}
        </Row>
        {row.message && (!row.working || row.action) && !withoutKey(row) && (
          <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 6 }}>
            {row.message}{row.action ? `. To do: ${row.action}.` : '.'}
          </div>
        )}
      </React.Fragment>
    );
  };
  return (
    <Card title="CLOUD PROVIDER CHECK" live={rows ? 'live' : undefined} sub={rows ? (bad ? `${bad} failing` : 'ok') : null}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6 }}>
        <button className="tool-btn" disabled={busy} onClick={() => run()}>{busy ? 'checking…' : 'check all providers'}</button>
        <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>one free request per key; nothing is generated</span>
      </div>
      {(rows || []).filter((row) => !withoutKey(row)).map(line)}
      {unset.length > 0 && (
        <details style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          <summary>{unset.length} without a key</summary>
          {unset.map(line)}
        </details>
      )}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{msg}</div>}
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>keys and provider replies are never shown</div>
    </Card>
  );
}
