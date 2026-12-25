/* Where the key to the stored secrets is (H187) — shown inside Integrations, above "Where each key comes from".

   The encrypted store opens with one key. It is stored in plain text in a file until the owner moves it into the
   computer's keychain here, and putting it back into the file asks for a confirmation that says so. Below that,
   the keys that .env still holds in plain text, each with a button that moves it into the encrypted store. The
   screen gets names and places, never a key; the recovery key is shown in the terminal only. */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { mono, refusalReason, useApi } from '../panel-kit';

export const STORED_SECRETS_PATH = '/api/admin/stored-secrets';
const KEY_PLACE_PATH = '/api/admin/stored-secrets/key-place';
const MOVE_PATH = '/api/admin/stored-secrets/move';

type Keychain = { name: string; label: string; missing: string };
type State = { key: { place: 'none' | 'file' | 'keychain' | 'environment'; keychain: string; label: string; path: string;
  problem: string; loose: number; available: Keychain[] }; in_plain_text: string[] };

const why = (err: any) => (err?.body?.detail && String(err.body.detail)) || refusalReason(err, String(err?.status || 'error'));
const small = { fontSize: 'var(--n-fs-meta)' };
const amber = { ...small, color: 'var(--amber)' };

export function StoredSecrets({ onChanged }: { onChanged?: () => void }) {
  const { d, e, reload } = useApi(STORED_SECRETS_PATH, true, true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [chosen, setChosen] = useState('');
  const [plain, setPlain] = useState(false);
  const state = d as State | null;
  const send = (call: Promise<any>, said: string) => {
    const left = (out: any) => ((out?.still_in || []) as { text: string }[]).map((line) => ` · ${line.text}`).join('');
    setBusy(true);
    setMsg(null);
    call.then((out: any) => { setMsg(said + left(out)); setPlain(false); reload(); onChanged?.(); })
      .catch((err: any) => setMsg(`not changed · ${why(err).replace(/^not changed: /, '')}`))
      .finally(() => setBusy(false));
  };
  const key = state?.key;
  const usable = (key?.available || []).filter((k) => !k.missing);
  const target = usable.find((k) => k.name === chosen) || usable[0];
  return (
    <section aria-labelledby="stored-secrets-title" style={{ marginTop: 10 }}>
      <h3 id="stored-secrets-title" style={{ ...small, margin: 0 }}>The key to your stored secrets</h3>
      {e && <div role="status" style={amber}>not loaded · {String(e)}</div>}
      {key?.place === 'none' && <div style={{ ...small, color: 'var(--ink-2)' }}>nothing is stored yet, so there is no key</div>}
      {key?.place === 'environment' && <div style={small}>NERVA_SECRET_KEY gives it. In a .env file it is stored in plain text.</div>}
      {key?.place === 'file' && <div style={amber}>stored in plain text in <span style={mono}>{key.path}</span></div>}
      {key?.place === 'keychain' && <div style={small}>kept in {key.label}</div>}
      {!!key?.problem && (
        <div role="status" style={{ ...small, color: 'var(--red)' }}>It cannot be read now: {key.problem}. Unlock the keychain and start Nerva again.</div>
      )}
      {!!key?.loose && <div style={amber}>{key.loose} other key file(s) are stored in plain text</div>}
      {key && (key.place === 'file' || key.place === 'none' || (key.place === 'keychain' && !!key.loose)) && (
        target ? (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
            {usable.length > 1 && (
              <select aria-label="keychain" value={target.name} disabled={busy} onChange={(ev) => setChosen(ev.target.value)}>
                {usable.map((k) => <option key={k.name} value={k.name}>{k.label}</option>)}
              </select>
            )}
            <button className="tool-btn" disabled={busy} onClick={() => send(
              apiPut(KEY_PLACE_PATH, { place: 'keychain', keychain: target.name }, { admin: true }),
              'moved · backups made from now on do not hold it: keep what "nerva secrets keychain recovery-key" shows in a safe place')}>
              keep it in {target.label}
            </button>
          </div>
        ) : <div style={{ ...small, color: 'var(--ink-2)' }}>this computer has no keychain that Nerva can use{key.available.map((k) => ` · ${k.label}: ${k.missing}`).join('')}</div>
      )}
      {key?.place === 'keychain' && !key.problem && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
          <label style={small}>
            <input type="checkbox" checked={plain} disabled={busy} onChange={(ev) => setPlain(ev.target.checked)} /> in a file it is stored in plain text
          </label>
          <button className="tool-btn" disabled={busy || !plain} onClick={() => send(
            apiPut(KEY_PLACE_PATH, { place: 'file', plain_text: true }, { admin: true }), 'it is in a file again')}>put it back into a file</button>
        </div>
      )}
      {!!state?.in_plain_text?.length && (
        <ul style={{ listStyle: 'none', margin: '6px 0 0', padding: 0 }} aria-label="keys in .env">
          {state.in_plain_text.map((name) => (
            <li key={name} style={{ ...small, padding: '4px 0' }}>
              <span style={mono}>{name}</span> is stored in plain text in .env{' '}
              <button className="tool-btn" disabled={busy} aria-label={`move ${name} into the encrypted store`} onClick={() => send(
                apiPost(MOVE_PATH, { name }, { admin: true }), `${name} moved · replace the key at its provider if a copy of .env ever left this computer`)}>move into the encrypted store</button>
            </li>
          ))}
        </ul>
      )}
      {msg && <div role="status" style={{ ...small, color: 'var(--ink-2)' }}>{msg}</div>}
    </section>
  );
}
