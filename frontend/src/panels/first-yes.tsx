/* GAP-0 — the first yes. In the first-run window Nerva proposes one harmless action, the
   person answers yes or no, and the window shows what came of it: the result, its line in the
   signed audit log and how long after the installation the first yes came.
   Reads GET /api/onboarding/first-yes and answers with POST to the same address; both are the
   owner's. The offer is the suggested Morning brief of the Jobs page: one answer settles both. */
import React, { useEffect, useRef, useState } from 'react';
import { counted } from '../romanian/words';
import { apiPost } from '../api/client';
import { showDateTime } from '../clock';
import { navigatePage, pageHref } from '../hud-routing';
import { note, notDone, SaidLine, Tag, useApi, type Said } from '../panel-kit';

type Entry = { title: string; ready: boolean; reason: string | null; state: string };
type FirstYesView = {
  state: 'offered' | 'accepted' | 'dismissed' | 'unavailable';
  blocked: string | null;
  offer: { name: string; schedule_text: string; timezone: string; revision: string } | null;
  job: { id: string; name: string; schedule_text: string; timezone: string; paused_reason: string | null } | null;
  run: { id: number; status: string; at: string; text: string; cut: boolean } | null;
  running: boolean;
  audit: { seq: number; action: string; at: string | null; verified: boolean; reason: string | null } | null;
  activation: { activated: boolean; seconds: number | null; inferred_start: boolean } | null;
};

const PATH = '/api/onboarding/first-yes';
const JOBS_PAGE = '/v2/jobs';
/** A run that waits for the scheduler is asked about this often, and at most this many times. */
const LOOK_AGAIN_MS = 1500;
const LOOKS = 20;

/** "9 minutes", for a number of seconds a person waited. */
export function waited(seconds: number): string {
  const whole = (size: number) => Math.floor(seconds / size);
  if (seconds >= 86400) return counted(whole(86400), 'day');
  if (seconds >= 3600) return counted(whole(3600), 'hour');
  return seconds >= 60 ? counted(whole(60), 'minute') : counted(whole(1), 'second');
}

function JobsLink({ children, onLeave }: { children: React.ReactNode; onLeave?: () => void }) {
  return <a className="console-link" href={pageHref(JOBS_PAGE)} onClick={(ev) => {
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;   // a new tab: the browser opens it
    ev.preventDefault();
    navigatePage(JOBS_PAGE);
    if (onLeave) onLeave();
  }}>{children}</a>;
}

function Outcome({ view, onLeave }: { view: FirstYesView; onLeave?: () => void }) {
  const { job, run, audit, activation } = view;
  return <>
    {!job ? <div>You said yes, and the job was deleted since.</div>
      : !run ? <div role="status">{view.running ? `${job.name} is scheduled. Its first run is about to start…`
        : `${job.name} is scheduled. It has not run yet.`}</div>
        : <>
          <div role="status">{run.status === 'ok' ? `${job.name} ran` : `${job.name} did not run (${run.status})`} · {showDateTime(run.at)}</div>
          <pre aria-label="Result" style={{ ...note, fontFamily: 'inherit', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '6px 0',
            borderLeft: '2px solid var(--panel-line)', paddingLeft: 8 }}>{run.text}</pre>
          {run.cut && <div>The result is longer than what is shown here.</div>}
        </>}
    {job?.paused_reason && <div style={{ color: 'var(--amber)' }}>Paused: {job.paused_reason}</div>}
    <div>{audit
      ? <>Audit log entry #{audit.seq} · <code>{audit.action}</code> · {audit.verified ? 'signature checked'
        : <span style={{ color: 'var(--red)' }}>the check failed{audit.reason ? ` (${audit.reason})` : ''}</span>}</>
      : 'The audit log has no entry of a yes to this job.'}</div>
    {activation?.activated && typeof activation.seconds === 'number' && <div>
      The first action you accepted came {waited(activation.seconds)} after {activation.inferred_start ? "Nerva's first start" : 'installation'}.</div>}
    {job && !job.paused_reason && <div>It runs again {job.schedule_text} ({job.timezone}).{' '}
      <JobsLink onLeave={onLeave}>Change or stop it in Scheduled jobs →</JobsLink></div>}
  </>;
}

export function FirstYes({ entry, onLeave }: { entry: Entry; onLeave?: () => void }) {
  const { d, e, status, loading, reload } = useApi(PATH, true, true);
  const view = d as FirstYesView | null;
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const looks = useRef(0);
  const [said, setSaid] = useState<Said>(null);
  const waiting = view?.state === 'accepted' && view.running && !view.run;
  useEffect(() => {
    if (!waiting || loading || looks.current >= LOOKS) return undefined;
    const timer = setTimeout(() => { looks.current += 1; reload(); }, LOOK_AGAIN_MS);
    return () => clearTimeout(timer);
  }, [waiting, loading, reload]);

  const answer = async (decision: 'accept' | 'dismiss') => {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    setSaid(null);
    try {
      await apiPost(PATH, decision === 'accept' ? { decision, revision: view?.offer?.revision } : { decision }, { admin: true });
    } catch (err) {
      setSaid({ bad: true, text: notDone('Your answer was not taken', err) });
    } finally {
      sending.current = false;
      setBusy(false);
      reload();      // what the hub holds now, also after an answer that got lost on the way
    }
  };

  const offer = view?.offer;
  return <section role="region" aria-label="Your first yes"
    style={{ ...note, border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, margin: '8px 0', overflowWrap: 'anywhere' }}>
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      <strong>{view?.state === 'accepted' || view?.state === 'dismissed' ? 'Your first action' : entry.title}</strong>
      {view?.state === 'offered' && !view.blocked && <Tag c="var(--green)">READY NOW</Tag>}
    </div>
    {!view && (e ? <div>{status === 401 || status === 403 ? 'Only the owner can answer this. Sign in as the owner first.'
      : `Not available: ${entry.reason || 'the hub did not answer'}.`}</div> : <div>…</div>)}
    {view?.state === 'unavailable' && <div>Not available: {entry.reason || 'nothing is offered'}.</div>}
    {offer && <>
      <div>Nerva proposes: <strong>{offer.name}</strong>, once now and then {offer.schedule_text} ({offer.timezone}).</div>
      <div>It reads Nerva's own task list, on the computer Nerva runs on, and writes a short summary. It uses no model, no key
        and no network. The result stays in Nerva: nothing is sent.</div>
      {view?.blocked && <div style={{ color: 'var(--amber)' }}>{view.blocked}</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap' }}>
        <button type="button" className="tool-btn" disabled={busy || loading || !!view?.blocked} onClick={() => void answer('accept')}>Yes, run it now</button>
        <button type="button" className="tool-btn" disabled={busy || loading} onClick={() => void answer('dismiss')}>No, do not offer it again</button>
      </div>
    </>}
    {view?.state === 'accepted' && <Outcome view={view} onLeave={onLeave} />}
    {view?.state === 'dismissed' && <div role="status">You said no. Nothing was scheduled.{' '}
      <JobsLink onLeave={onLeave}>Scheduled jobs has other ready-made ones →</JobsLink></div>}
    <SaidLine said={said} />
  </section>;
}
