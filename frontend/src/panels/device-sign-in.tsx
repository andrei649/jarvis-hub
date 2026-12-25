/* H159 — sign another device in without typing the owner secret there.

   The owner asks for a one-time code here and enters it on the other device's sign-in screen
   ("I have a one-time code"). The hub gives it only to the owner, takes it once and for five
   minutes, and the page forgets it when that time is over. */
import React, { useEffect, useState } from 'react';
import { apiPost } from '../api/client';
import { note, refusalReason } from '../panel-kit';

export function DeviceSignIn() {
  const [code, setCode] = useState('');
  const [minutes, setMinutes] = useState(0);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState('');

  useEffect(() => {
    if (!code) return undefined;
    const timer = setTimeout(() => setCode(''), minutes * 60_000);
    return () => clearTimeout(timer);
  }, [code, minutes]);

  const ask = () => {
    if (busy) return;
    setBusy(true); setRefused(''); setCode('');
    apiPost<{ code: string; expires_in: number }>('/api/auth/code', undefined, { admin: true })
      .then((answer) => { setMinutes(Math.max(1, Math.round(answer.expires_in / 60))); setCode(answer.code); })
      .catch((err) => setRefused(err?.body?.message || refusalReason(err, 'no code')))
      .finally(() => setBusy(false));
  };

  return (
    <div data-testid="device-sign-in" style={{ display: 'grid', gap: 6, justifyItems: 'start' }}>
      <button className="tool-btn" type="button" disabled={busy} onClick={ask}>
        {code ? 'NEW CODE' : 'SIGN IN ANOTHER DEVICE'}
      </button>
      {code ? <>
        <output aria-label="One-time code" style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--n-fs-title)',
          letterSpacing: '0.08em', userSelect: 'all' }}>{code}</output>
        <div style={{ ...note, maxWidth: 420 }}>
          {`On the other device open Nerva by its network address, choose “I have a one-time code” and enter this. `
            + `It works once, within ${minutes} minutes, and signs that device in as the owner.`}
        </div>
      </> : null}
      {refused ? <div role="alert" style={{ ...note, color: 'var(--red)' }}>{refused}</div> : null}
    </div>
  );
}

export default DeviceSignIn;
