import React, { lazy, Suspense, useEffect, useId, useRef } from 'react';
import { SessionHeartbeat } from './session-heartbeat';
import type { ChatAgent } from './chat-routing-policy';

const JobsPanel = lazy(() => import('./panels/jobs').then(module => ({ default: module.JobsPanel })));

export function ChatJobsDialog({ lang, opener, onClose, sessionId, instance, agent, agents, onHeartbeatChange }: { lang: string; opener: HTMLElement | null; onClose: () => void; sessionId: string; instance: string | null; agent: string; agents: ChatAgent[]; onHeartbeatChange: (exists: boolean) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const ro = lang === 'ro';
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    dialog.querySelector<HTMLButtonElement>('button')?.focus();
    return () => { dialog.close(); if (opener?.isConnected) opener.focus(); };
  }, [opener]);
  return <dialog ref={ref} aria-labelledby={titleId} aria-modal="true"
    style={{ width: 'min(960px, calc(100vw - 32px))', maxHeight: '90vh', overflowY: 'auto', boxSizing: 'border-box',
      padding: 20, border: '1px solid var(--panel-line)', borderRadius: 8, background: 'var(--void)', color: 'var(--ink)' }}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onKeyDown={event => { event.stopPropagation(); if (event.key === 'Escape') { event.preventDefault(); onClose(); } }}>
    <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 16 }}>
      <h2 id={titleId}>{ro ? 'Sarcini programate' : 'Scheduled jobs'}</h2>
      <button type="button" className="tool-btn" onClick={onClose}>{ro ? 'Închide' : 'Close'}</button>
    </header>
    <SessionHeartbeat key={`${sessionId}:${instance}`} lang={lang} sessionId={sessionId} instance={instance} agent={agent} agents={agents} onAvailabilityChange={onHeartbeatChange} />
    <section aria-label={ro ? 'Alte sarcini programate' : 'Other scheduled jobs'}>
      <h3>{ro ? 'Alte sarcini programate' : 'Other scheduled jobs'}</h3>
      <Suspense fallback={<p role="status">{ro ? 'Se încarcă sarcinile…' : 'Loading jobs…'}</p>}><JobsPanel /></Suspense>
    </section>
  </dialog>;
}
