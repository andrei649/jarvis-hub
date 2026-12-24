/* Where each key comes from (H494) — shown inside Integrations.

   One row per provider or bot key that is stored somewhere: the place Nerva uses for it, whether
   that place gives a value now, and every other place that also holds it. A provider or bot key
   bound to a password manager or vault has no second home: when the source refuses it, Nerva
   goes without it. Another mapped name serves approved actions only, so a copy that some other
   part of Nerva still reads is named as such (`still_read`; `library` when a library reads it by
   itself). `replaced_by` is the bound name its provider reads instead of this one. The sources are set up on Nerva's own machine (`nerva secrets`), so
   this screen only reads and asks again; it never receives a value. */
import React, { useState } from 'react';
import { apiPost } from '../api/client';
import { Tag, mono, refusalReason, useApi } from '../panel-kit';

export const SECRET_SOURCES_PATH = '/api/admin/secret-sources';
const REFRESH_PATH = '/api/admin/secret-sources/refresh';

type KeyRow = { name: string; source: string; state: string; kind: 'key' | 'handle'; conflicts: string[];
  still_read?: string[]; waiting?: string[]; library?: string | null; replaced_by?: string | null;
  checked_at: number | null; seconds_left: number | null };

const PLACE: Record<string, string> = {
  managed: 'your administrator', env: '.env', hub: 'the key stored in Integrations', broker: 'the encrypted secret store',
  onepassword: '1Password', vault: 'the vault', command: 'the password manager on this machine', bitwarden: 'Bitwarden Secrets Manager',
  unreadable: 'an external source',
};
const STATE: Record<string, [string, string]> = {
  ok: ['in use', 'var(--green)'],
  on_use: ['read when an approved action uses it', 'var(--ink-2)'],
  pending: ['not checked yet', 'var(--ink-2)'],
  missing: ['refused: the source has no such value', 'var(--red)'],
  expired: ['refused: expired', 'var(--red)'],
  revoked: ['refused: revoked', 'var(--red)'],
  auth_failed: ['refused: the source did not accept Nerva, or is locked', 'var(--red)'],
  not_configured: ['refused: the source has no stored token', 'var(--red)'],
  binary_missing: ['refused: the program is missing', 'var(--red)'],
  ref_invalid: ['refused: the reference is not valid', 'var(--red)'],
  network: ['refused: the source cannot be reached', 'var(--red)'],
  timeout: ['refused: the source did not answer in time', 'var(--red)'],
  internal: ['refused: the source gave no usable answer', 'var(--red)'],
  ended: ["refused: the same key was ended at another name's source", 'var(--red)'],
};
const PART: Record<string, string> = { stored: 'the stored keys', plugins: 'the plugins', models: 'the model router', telegram: 'the Telegram bot' };
const place = (id: string) => PLACE[id] || id;
const small = { fontSize: 'var(--n-fs-meta)' };

export function SecretSources({ onChanged }: { onChanged?: () => void }) {
  const { d, e, reload } = useApi(SECRET_SOURCES_PATH, true, true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const rows: KeyRow[] = Array.isArray((d as any)?.keys) ? (d as any).keys : [];
  const refresh = () => {
    setBusy(true);
    apiPost(REFRESH_PATH, {}, { admin: true })
      .then((r: any) => {
        setMsg(r?.changed?.length ? `changed: ${r.changed.join(', ')}` : 'asked again · nothing changed');
        reload();
        onChanged?.();
      })
      .catch((err: any) => setMsg(`not asked · ${refusalReason(err, String(err?.status || 'error'))}`))
      .finally(() => setBusy(false));
  };
  return (
    <section aria-labelledby="secret-sources-title" style={{ marginTop: 10 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <h3 id="secret-sources-title" style={{ ...small, margin: 0 }}>Where each key comes from</h3>
        <button className="tool-btn" disabled={busy} onClick={refresh}>ask the sources again</button>
        {msg && <span role="status" style={{ ...small, color: 'var(--ink-2)' }}>{msg}</span>}
      </div>
      {e && <div role="status" style={{ ...small, color: 'var(--amber)' }}>not loaded · {String(e)}</div>}
      {d && (d as any).readable === false && (
        <div role="status" style={{ ...small, color: 'var(--red)' }}>The encrypted store cannot be opened. Keys bound to an external source are refused.</div>
      )}
      {d && (d as any).readable !== false && !rows.length && <div style={{ ...small, color: 'var(--ink-2)' }}>no key is stored yet</div>}
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="where each key comes from">
        {rows.map((r) => {
          const [label, color] = r.replaced_by ? [`not used while ${r.replaced_by} comes from its source`, 'var(--ink-2)'] : STATE[r.state] || ['refused', 'var(--red)'];
          const stillRead = r.still_read || [];
          const unused = r.conflicts.filter((c) => !stillRead.includes(c));
          return (
            <li key={r.name} style={{ ...small, padding: '4px 0', borderBottom: '1px solid var(--panel-line)' }}>
              <span style={mono}>{r.name}</span> · from {place(r.source)} <Tag c={color}>{label}</Tag>
              {r.seconds_left != null && <span style={{ color: 'var(--ink-2)' }}> asked again within {Math.max(1, Math.ceil(r.seconds_left / 60))} min</span>}
              {!!r.waiting?.length && (
                <div style={{ color: 'var(--amber)' }}>the last change has not reached {r.waiting.map((w) => PART[w] || w).join(', ')} yet; Nerva keeps trying</div>
              )}
              {!!unused.length && (
                <div style={{ color: 'var(--amber)' }}>also held by {unused.map(place).join(', ')}; that copy is not used</div>
              )}
              {stillRead.map((c) => (
                <div key={c} style={{ color: 'var(--amber)' }}>also held by {place(c)}; {c === 'env' && r.library
                  ? `${r.library} uses that one` : r.kind === 'key' ? 'approved actions use that one' : `an approved action does not use it, any other part of Nerva that reads ${r.name} does`}</div>
              ))}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
