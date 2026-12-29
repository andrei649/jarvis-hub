/* The chat boxes for web pages (H10.1): make one, copy the line for the page, withdraw it. The
   list is `GET /api/admin/widgets`; the line has the browser of a visitor load the box from
   `/api/widget/<its token>`, so it is that page that calls that address, never this one. */
import React, { useState } from 'react';
import { apiDelete, apiPost } from '../api/client';
import { appUrl } from '../base-path';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { State, arr, inpS, mono, note, refusalReason, useApi } from '../panel-kit';
import { say } from '../romanian/words';

/** The line that puts the box on a page. A token is letters, digits, - and _ only. */
export function widgetLine(token: string): string {
  const line = document.createElement('script');      // never put on this page, so it loads nothing
  line.src = new URL(appUrl(`/api/widget/${encodeURIComponent(token)}`), window.location.href).href;
  return line.outerHTML;
}

function Boxes() {
  const { d, e, loading, reload } = useApi('/api/admin/widgets', true, true);
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState('');
  const boxes = e ? [] : arr(d, 'widgets').filter((w: any) => typeof w?.token === 'string');
  const run = (ask: () => Promise<unknown>, done: string) => {
    setBusy(true); setSaid('');
    return ask().then(() => setSaid(done)).catch((err) => setSaid(`${say('Not done:')} ${refusalReason(err)}`))
      .finally(() => { setBusy(false); reload(); });
  };
  return <div>
    <p>Whoever opens the page can write to Nerva in it. The page has to reach this hub at the address in the line, and its own address has to be in <code>JARVIS_CORS_ORIGINS</code>, or the box shows a connection error.</p>
    <State e={e} loading={loading && !d} n={d ? boxes.length : undefined} />
    {boxes.map((box: any) => <div key={box.token} role="group" aria-label={box.title} style={{ margin: '8px 0' }}>
      <strong>{box.title}</strong>{' '}
      <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="withdraw" disabled={busy}
        prompt="The pages that have this line lose their chat box. A new one has another line."
        onConfirm={() => run(() => apiDelete(`/api/admin/widgets/${encodeURIComponent(box.token)}`, { admin: true }), say('Withdrawn.'))} />
      <pre style={{ ...mono, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', userSelect: 'all', margin: '4px 0' }}>{widgetLine(box.token)}</pre>
    </div>)}
    <form style={{ display: 'flex', gap: 6 }} onSubmit={(event) => { event.preventDefault();
      void run(() => apiPost('/api/admin/widgets', { title: title.trim() || 'Nerva' }, { admin: true }).then(() => setTitle('')), say('Made. Copy its line into the page.')); }}>
      <input aria-label="Name on the box" placeholder="Name on the box" value={title} maxLength={80} onChange={(event) => setTitle(event.target.value)} style={{ ...inpS, flex: 1, minWidth: 0 }} />
      <button className="tool-btn" type="submit" disabled={busy}>make a chat box</button>
    </form>
    {said && <p role="status">{said}</p>}
  </div>;
}

export function SiteWidgets() {
  const [opened, setOpened] = useState(false);
  return <details style={{ ...note, marginTop: 6 }} onToggle={(event) => { if (event.currentTarget.open) setOpened(true); }}>
    <summary>Put a chat box on a web page</summary>
    {opened && <Boxes />}
  </details>;
}
