/* One sign-in to Google or Spotify, from the button to "connected" (H188). The hub gives the
   address; it opens in a new tab, and this row waits for the outcome. A browser that is not on
   the hub's computer ends on an address it cannot open: the owner pastes that address here. */
import React, { useEffect, useRef, useState } from 'react';
import { apiPost } from '../api/client';
import { inpS } from '../panel-kit';
import { sentence } from './model-in-use';

export type Progress = { id: string; state: 'waiting' | 'connected' | 'failed' | 'expired'; said: string } | null | undefined;
type Started = { url: string; id: string; binding: string; returns_here: boolean; provider: string; expires_in: number };
const LATE = 'The sign-in was not finished in time. Connect again.';

/** The provider's own https page, or this hub's own start address; anything else is not a link. */
export function signInUrl(value: unknown): string | null {
  try {
    const url = new URL(String(value));
    if (url.username || url.password) return null;
    const ours = url.hostname === '127.0.0.1' && url.pathname === '/api/oauth/start';
    return url.protocol === 'https:' || (url.protocol === 'http:' && ours) ? url.href : null;
  } catch { return null; }
}

/** What the tag of a row says about the stored sign-in. */
export const signInWord = (s: any) => (s.connected ? 'connected' : s.damaged ? 'damaged sign-in' : s.missing_permission ? 'no permission'
  : s.state === 'revoked' ? 'ended by the provider' : s.state === 'expired' ? 'expired' : 'not connected');

export function AccountConnect({ service, name, connected, progress, poll, onChanged }: {
  service: string; name: string; connected: boolean; progress: Progress;
  /** Reads the account states again; onChanged also reads what else depends on them. */
  poll: () => void; onChanged: () => void }) {
  const [started, setStarted] = useState<Started | null>(null);
  const [pasted, setPasted] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const url = started && signInUrl(started.url);
  const mine = started && progress?.id === started.id ? progress : null;
  const over = mine && mine.state !== 'waiting' ? mine : null;
  // "Signed in" stops being true when the account is disconnected.
  const shown = over && (over.state !== 'connected' || connected) ? over : null;
  const waiting = !!started && !over;
  const begin = () => {
    setBusy(true); setMsg(''); setPasted(''); setStarted(null);
    apiPost<Started>(`/api/oauth/${service}/connect`, {}, { admin: true })
      .then((r) => {
        const opens = signInUrl(r.url);
        if (!opens) { setMsg('not done · the hub gave no address that can be opened'); return; }
        setStarted(r);
        try { window.open(opens, '_blank', 'noopener'); } catch { /* the link is shown */ }
        poll();
      })
      .catch((err: any) => setMsg(`not done · ${sentence(err)}`))
      .finally(() => setBusy(false));
  };
  const call = useRef({ poll, onChanged });
  useEffect(() => { call.current = { poll, onChanged }; });
  useEffect(() => {
    if (!waiting) return undefined;
    const until = Date.now() + (started.expires_in || 600) * 1000;
    const timer = window.setInterval(() => {
      // A hub that was restarted knows nothing of this sign-in and would never say it is over.
      if (Date.now() > until) { setStarted(null); setMsg(LATE); } else call.current.poll();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [waiting, started]);
  const ended = over?.state;
  useEffect(() => { if (ended) call.current.onChanged(); }, [ended]);
  const finish = (ev: React.FormEvent) => {
    ev.preventDefault();
    let back: URLSearchParams;
    try { back = new URL(pasted.trim()).searchParams; } catch { setMsg('not done · that is not an address'); return; }
    if (!back.get('state')) { setMsg('not done · paste the whole address the browser ended on'); return; }
    setBusy(true); setMsg('');
    apiPost('/api/oauth/callback', { code: back.get('code') || '', state: back.get('state'), error: back.get('error') || '', binding: started?.binding || '' }, { admin: true })
      .catch((err: any) => setMsg(`not done · ${sentence(err)}`))
      .finally(() => { setBusy(false); setPasted(''); poll(); });
  };
  const said = msg || (shown && (shown.state === 'connected' ? `Signed in: ${shown.said}.`
    : shown.state === 'expired' ? LATE : `not done · ${shown.said}. Connect again.`));
  return <>
    {!connected && <button className="tool-btn" disabled={busy} aria-label={`connect ${name}`} onClick={begin}>connect</button>}
    {waiting && url && <div style={{ flexBasis: '100%', fontSize: 'var(--n-fs-meta)' }}>
      Finish on the {started.provider} page in your browser; this row changes by itself.{' '}
      <a href={url} target="_blank" rel="noopener noreferrer">open the page</a>{' '}
      <button className="tool-btn" onClick={() => { void navigator.clipboard?.writeText(url); }}>copy its address</button>
      <form onSubmit={finish} style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
        <label htmlFor={`sign-in-back-${service}`}>{started.returns_here
          ? 'If the browser says the page cannot be reached, paste the address it ended on:'
          : 'Your browser is not on the hub\'s computer, so it will end on a page it cannot reach. Paste that address:'}</label>
        <input id={`sign-in-back-${service}`} value={pasted} autoComplete="off" spellCheck={false}
          onChange={(ev) => setPasted(ev.target.value)} style={{ ...inpS, minWidth: 200 }} />
        <button className="tool-btn" type="submit" disabled={busy || !pasted.trim()}>finish</button>
      </form>
    </div>}
    {said && <div role="status" style={{ flexBasis: '100%', fontSize: 'var(--n-fs-meta)' }}>{said}</div>}
  </>;
}
