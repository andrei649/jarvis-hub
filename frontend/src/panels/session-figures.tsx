import React, { useEffect, useState } from 'react';
import { apiGet } from '../api/client';
import { note, refusalReason } from '../panel-kit';
import { MeterBar } from './context-meter';
import { SESSION_USAGE_PATH, UsageRows } from './session-usage';

/* H236 — what one conversation used and how full it is, under its row in Sessions.
   GET /api/analytics/session-usage?session_id= is the cost ledger's row (measured by the providers);
   GET /sessions/{id}/context is the meter of its next request (estimated). Each half says so for itself. */

type Half = { data?: any; problem?: string };
const read = (path: string, set: (half: Half) => void) => apiGet<any>(path, { admin: true })
  .then(data => set({ data }), error => set({ problem: refusalReason(error) }));

export function SessionFigures({ session }: { session: string }) {
  const [used, setUsed] = useState<Half>({});
  const [context, setContext] = useState<Half>({});
  useEffect(() => {
    let here = true;
    const only = (set: (half: Half) => void) => (half: Half) => { if (here) set(half); };
    void read(`${SESSION_USAGE_PATH}?session_id=${encodeURIComponent(session)}`, only(setUsed));
    void read(`/sessions/${encodeURIComponent(session)}/context`, only(setContext));
    return () => { here = false; };
  }, [session]);
  const meter = context.data;
  return <section aria-label={`usage of ${session}`} style={{ padding: 8, borderBottom: '1px solid var(--panel-line)' }}>
    {used.problem && <div role="alert" style={note}>What it used could not be read: {used.problem}</div>}
    {used.data?.found === false && <div style={note}>No model use is recorded for this conversation. A copy of a conversation starts at zero.</div>}
    {used.data?.found === true && <UsageRows usage={used.data.usage} />}
    {context.problem && <div role="alert" style={note}>How full it is could not be read: {context.problem}</div>}
    {meter && <>
      <div style={{ ...note, margin: '6px 0' }}>Its next message starts with about {Number(meter.used).toLocaleString()} of {Number(meter.window).toLocaleString()} tokens ({meter.percent}%) · model {meter.model || 'default'}</div>
      <MeterBar meter={meter} />
      <div style={note}>{(meter.categories || []).map((part: any) => `${part.name} ${Number(part.tokens).toLocaleString()}`).join(' · ')}</div>
    </>}
  </section>;
}
