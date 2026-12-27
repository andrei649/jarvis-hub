/* SCHEDULED JOBS — the owner's own recurring jobs (Hermes absorption, wave 2b).

   Reads GET /api/jobs, GET /api/jobs/suggestions and GET /api/jobs/blueprints; arms with POST /api/jobs; edits an
   existing one with PATCH /api/jobs/{id}; drives one with POST /api/jobs/{id}/run, /pause, /resume;
   removes one with DELETE /api/jobs/{id}; and lists a job's attempts from GET /api/jobs/{id}/runs. Every route is admin-guarded on the backend
   — arming autonomous work is the owner's decision — so every call here carries the admin
   token, and a refusal is printed in the backend's own words (refusalReason), never
   swallowed.

   Honesty contract:
   · `scheduler.alive:false` is rendered as an amber warning that nothing will fire; a list
     of jobs under a green chip while the scheduler is down would be a lie about the future.
   · a job that paused itself shows its `paused_reason` verbatim — "3 consecutive failures;
     last: …" is the owner's diagnosis, not a label to hide.
   · `run` shows the recorded run's status and summary, including `skipped` and its reason
     (emergency stop, paused); a forced run that was skipped is not a success.
   · a `task` job never executes here: the backend enqueues it for the autonomy policy, and
     the summary says so.

   NOTE: never spell a route path in this comment unless the panel calls it —
   tests/test_hud_v2_parity.py:_has_caller matches comment text as a caller. */
import React, { useEffect, useRef, useState } from 'react';
import { defaultTarget, OptionsEditor, ScheduleBuilder, JobOptions, type JobTarget } from './job-builder';
import { JobCreateDialog } from './job-create-dialog';
import { fieldsOf, readBlueprintLink, readFormValues, type Blueprint, type BlueprintField, type FormValues } from './blueprint-values';
import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from '../api/client';
import { appUrl } from '../base-path';
import { ReplyFiles, replyFiles } from '../home/talk/ReplyFiles';
// The panel keeps its last answer in a `note` state, so the kit's note style is noteS here.
import { useApi, arr, mono, note as noteS, Card, State, Row, Tag, actA, refusalReason, inpS } from '../panel-kit';
import { useSelectionGuard, guardRefusal, type GuardFlags } from '../selection-guard';
import { usePageHeader } from '../page-header';
import { navigateHud } from '../hud-routing';
import { useAppearanceContext } from '../theme/appearance-context';
import { LABEL } from '../theme/type';
import { onOwnerClock, showOffset, showStamp, two } from '../clock';
import { inTwo, pageIsRomanian, useRomanian } from '../page-lang';
import { blueprintAbout, blueprintTitle, fieldLabel, optionWord, statusWord, summaryWords } from './job-words';
import { defineStrings, pick } from '../frame/strings';

/** H450 — a one-shot's time, on the owner's clock: "once at 2026-10-01 09:00", "o dată, pe 01.10.2026 la 09:00". */
export function onceAt(job: any, ro = pageIsRomanian()): string {
  const when = job?.run_at ? new Date(job.run_at) : null;
  if (!when || Number.isNaN(when.getTime())) return '';
  const p = onOwnerClock(when);
  if (ro) return `o dată, pe ${two(p.day)}.${two(p.month)}.${p.year} la ${two(p.hour)}:${two(p.minute)}`;
  return `once at ${p.year}-${two(p.month)}-${two(p.day)} ${two(p.hour)}:${two(p.minute)}`;
}

/** H687 — what happens next, as the hub reports it: a first run now, or the wait for the cadence. */
export function armNote(reply: any, ro = pageIsRomanian()): string {
  const t = inTwo(ro);
  const job = reply?.job || {};
  const cadence = `${job.schedule_text || ''} (${job.one_shot ? onceAt(job, ro) : job.cron || ''})`;
  const armed = t('armed', 'programată');
  if (reply?.replayed === true) return `${t('confirmed · existing job', 'confirmat · sarcina existentă')} ${job.id || ''} · ${reply.confirmation || cadence}`;
  if (typeof reply?.confirmation === 'string' && reply.confirmation) return `${armed} · ${reply.confirmation}`;
  if (job.one_shot) return `${armed} · ${cadence}`;   // H450: no cadence and never a first run
  return reply?.first_run ? `${armed} · ${t('first run now, then', 'prima rulare acum, apoi')} ${cadence}` : `${armed} · ${cadence}, ${t('on its cadence', 'după program')}`;
}

/** "refused · why": what the page did not do, and the reason of the hub or of the page. */
const refusal = (why: string): string => `${pageIsRomanian() ? 'refuzat' : 'refused'} · ${why}`;
const isRefusal = (note: string): boolean => /^refu(?:sed|zat) · /.test(note);

const JOBS_PATH = '/api/jobs';
const BLUEPRINTS_PATH = '/api/jobs/blueprints';
const CREATE_ATTEMPTS = 'nerva.job-create-attempts.v1';

type CreateAttempts = Record<string, string>;
function savedAttempts(): CreateAttempts {
  const raw = sessionStorage.getItem(CREATE_ATTEMPTS);
  const attempts = raw ? JSON.parse(raw) : {};
  if (!attempts || typeof attempts !== 'object' || Array.isArray(attempts) ||
      Object.entries(attempts).some(([digest, key]) => !/^(?:pending|[a-f0-9]{64})$/.test(digest) || typeof key !== 'string' || !/^[a-f0-9]{32}$/.test(key)))
    throw new Error('invalid saved job creation attempts');
  return attempts;
}

async function creationDigest(body: Record<string, unknown>): Promise<string> {
  // Plain HTTP on a LAN lacks subtle. Share one pending key and let the hub reject changed fields.
  if (!crypto.subtle) return 'pending';
  const canonical = JSON.stringify(body, (_, value) =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]]))
      : value);
  const bytes = new TextEncoder().encode(canonical);
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
}

function creationKey(digest: string): string {
  const attempts = savedAttempts();
  if (attempts[digest]) return attempts[digest];
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
  sessionStorage.setItem(CREATE_ATTEMPTS, JSON.stringify({...attempts, [digest]: key}));
  return key;
}

function clearCreationKey(digest: string, key: string): void {
  const attempts = savedAttempts();
  if (attempts[digest] === key) {
    delete attempts[digest];
    sessionStorage.setItem(CREATE_ATTEMPTS, JSON.stringify(attempts));
  }
}

type RunReceipt = {id:string; job_id:string; status:string; created_at?:string; reason?:string; run?:{status:string; summary:string}|null};
const pendingReceipt = (r:RunReceipt) => ['queued','running','waiting'].includes(r.status);
const receiptText = (r:RunReceipt, ro: boolean) => r.status === 'completed' && r.run
  ? `${statusWord(r.run.status, ro)} · ${summaryWords(r.run.summary, ro)}`
  : `${r.status === 'queued' ? (ro ? 'acceptată · în coadă' : 'accepted · queued') : statusWord(r.status, ro)} · ${r.reason || `${ro ? 'cererea' : 'request'} ${r.id}`}`;
const EM = '—';

const Note = ({ c, children }: { c?: any; children?: any }) => (
  <div style={{ fontSize: 'var(--n-fs-meta)', lineHeight: 1.5, color: c || 'var(--ink-2)', padding: '3px 0 5px' }}>{children}</div>
);

const stateOf = (job: any): { label: string; color: string } => {
  if (job?.options?.repeat && job.attempts >= job.options.repeat) return { label: 'complete', color: 'var(--ink-2)' };
  if (job?.one_shot && job.attempts >= 1) return { label: 'done', color: 'var(--ink-2)' };   // H450: ran its one time
  if (job?.paused_reason) return { label: 'paused', color: 'var(--amber)' };
  if (job?.enabled === false) return { label: 'off', color: 'var(--ink-2)' };
  return { label: 'on', color: 'var(--green)' };
};

const STATUS_COLOR: Record<string, string> = {
  ok: 'var(--green)',
  failed: 'var(--red)',
  skipped: 'var(--amber)',
};

type RecordedRun = { id: number; job_id: string; status: string; started_at: string; finished_at?: string; summary?: string; error?: string | null; attachments?: unknown };

function RunHistoryRow({ run, showJob = false, ro }: { run: RecordedRun; showJob?: boolean; ro: boolean }) {
  const text = summaryWords(run.summary || run.error || '', ro);
  const separateError = run.error && run.error !== (run.summary || run.error) ? run.error : null;
  const long = text.length > 140;
  const preview = <>
    {Number.isInteger(run.id) && run.id > 0 && <><code>#{run.id}</code> · </>}
    {showJob && <><span style={mono}>{run.job_id}</span> · </>}
    <span style={{ color: STATUS_COLOR[run.status] || 'var(--ink-2)' }}>{statusWord(run.status, ro)}</span> · {showStamp(run.started_at)}{run.finished_at && ` → ${showStamp(run.finished_at)}`} · {long ? text.slice(0, 140) + '…' : text}
  </>;
  return <Note>{long || separateError ? <details style={{ overflowWrap: 'anywhere' }}>
    <summary>{preview}</summary>
    {long && <p style={{ whiteSpace: 'pre-wrap' }}>{text}</p>}
    {separateError && <p style={{ whiteSpace: 'pre-wrap' }}>{ro ? 'Eroare' : 'Error'} · {separateError}</p>}
  </details> : preview}
  <ReplyFiles files={replyFiles(run.attachments)} lang={ro ? 'ro' : 'en'} /></Note>;
}

function RunHistory({path, limit, jobId, ro}: {path: string; limit: number; jobId?: string; ro: boolean}) {
  const [rows, setRows] = useState<RecordedRun[]>([]);
  const [before, setBefore] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const busy = useRef(false);
  const generation = useRef(0);
  const label = (en: string, romanian: string) => ro ? romanian : en;
  const subject = jobId ? 'attempts' : 'recent runs';
  const load = async (cursor?: number) => {
    if (busy.current) return;
    busy.current = true;
    const request = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const reply: any = await apiGet(`${path}?limit=${limit}${cursor ? `&before=${cursor}` : ''}`, {admin: true});
      if (request !== generation.current) return;
      const incoming = arr(reply, 'runs') as RecordedRun[];
      setRows(current => cursor
        ? [...current, ...incoming.filter(run => !current.some(row => row.id === run.id))]
        : incoming);
      setBefore(Number.isInteger(reply?.next_before) && reply.next_before > 0 ? reply.next_before : null);
    } catch (reason) {
      if (request === generation.current) setError(refusalReason(reason));
    } finally {
      if (request === generation.current) { busy.current = false; setLoading(false); }
    }
  };
  useEffect(() => {
    void load();
    return () => { generation.current++; busy.current = false; };
  }, [path]);
  return <div role="region" aria-label={jobId ? `job attempts ${jobId}` : 'cross-job recent runs'} style={{padding: '4px 0'}}>
    <div style={{display: 'flex', gap: 6, flexWrap: 'wrap'}}>
      <button type="button" className="tool-btn" disabled={loading} onClick={() => void load()} aria-label={label(`Refresh ${subject}`, 'Actualizează istoricul')}>
        {label(`Refresh ${subject}`, 'Actualizează istoricul')}</button>
      {before != null && <button type="button" className="tool-btn" disabled={loading} onClick={() => void load(before)} aria-label={label(`Older ${subject}`, 'Rulări mai vechi')}>
        {label(`Older ${subject}`, 'Rulări mai vechi')}</button>}
    </div>
    {loading && <Note>{label('Loading runs…', 'Se încarcă rulările…')}</Note>}
    {error && <div role="alert"><Note c="var(--red)">{label('Could not load runs', 'Nu s-au putut încărca rulările')} · {error}</Note></div>}
    {!loading && rows.length === 0 && !error && <Note>{jobId ? label('no attempts recorded yet', 'nicio rulare înregistrată') : label('no cross-job runs recorded yet', 'nicio rulare înregistrată')}</Note>}
    {rows.map((run, index) => <RunHistoryRow key={run.id ?? `${run.job_id}-${run.started_at}-${index}`} run={run} showJob={!jobId} ro={ro} />)}
  </div>;
}

function SchedulerDiagnostics({scheduler, jobs, ro, error, loading, reload}: {
  scheduler: any; jobs: any[]; ro: boolean; error: any; loading: boolean; reload: () => void;
}) {
  const pulse = scheduler?.pulse;
  if (!pulse) return null;
  const label = (en: string, romanian: string) => ro ? romanian : en;
  const state = ({fresh: label('fresh', 'recentă'), waiting: label('waiting for first callback', 'așteaptă primul apel'),
    stale: label('stale', 'învechită'), paused: label('paused', 'în pauză'),
    stopped: label('stopped', 'oprită'), unavailable: label('unavailable', 'indisponibilă')} as Record<string, string>)[pulse.state] || pulse.state;
  const owner = scheduler.owner;
  // The runtime coordinator beside a hub is a normal install, unless its heartbeat stopped.
  const ownerState = ({this_process: label('this hub', 'acest hub'),
    other_process: owner?.expected ? label('the runtime coordinator, which runs beside the hub',
        'coordonatorul de rulare, care merge alături de hub')
      : owner?.role === 'coordinator' ? label('the runtime coordinator, which has stopped sending its heartbeat. Restart its service: jarvis-runtime, or runtime-coordinator in Docker',
        'coordonatorul de rulare, care nu mai trimite semnal. Repornește-i serviciul: jarvis-runtime sau, în Docker, runtime-coordinator')
      : label('another process. Stop it if you did not start it',
        'alt proces. Oprește-l dacă nu l-ai pornit tu'),
    unowned: label('none', 'niciunul')} as Record<string, string>)[owner?.state] || label('not verified', 'neverificat');
  const ownerProcess = ({verified: label('verified by process start', 'verificat prin pornirea procesului'),
    gone: label('that process has ended', 'acel proces s-a încheiat'),
    reused: label('that PID now belongs to another process', 'acel PID aparține acum altui proces')} as Record<string, string>)[owner?.process]
    || label('identity not verified', 'identitate neverificată');
  const recovery = scheduler.recovery;
  const scan = ({not_run: label('not run', 'neefectuată'), running: label('running', 'în curs'),
    complete: label('complete', 'completă'), incomplete: label('incomplete', 'incompletă'),
    skipped: label('skipped', 'omisă'), failed: label('failed', 'eșuată'),
    unavailable: label('unavailable', 'indisponibilă')} as Record<string, string>)[recovery?.scan] || label('unavailable', 'indisponibilă');
  const action = (row: any) => {
    if (row.action === 'merged') return label('merged with existing request. The merge alone does not prove a run or delivery',
      'asociată unei cereri existente. Asocierea singură nu dovedește rularea sau livrarea');
    if (row.action === 'queued') return label('queued', 'pusă în coadă');
    if (row.action === 'legacy') return label('legacy record. Slot outcome unknown', 'înregistrare veche. Rezultatul intervalului este necunoscut');
    if (row.reason === 'outside_window') return label('missed: outside recovery window', 'ratată: în afara ferestrei de recuperare');
    if (row.reason === 'boot_limit') return label('missed: startup recovery limit', 'ratată: limita de recuperare la pornire');
    return label('missed', 'ratată');
  };
  const wake = scheduler.wake;
  const wakes = !wake ? '' : wake.problem ? `${label('nothing starts it for its next job', 'nimic nu îl pornește pentru sarcina următoare')}. ${wake.problem}`
    : wake.trigger === 'off' ? label('its jobs wait until you start it. Set jobs.wake in Settings to have it started',
      'sarcinile așteaptă până îl pornești. Alege jobs.wake în Setări ca să fie pornit')
    : `${wake.trigger === 'computer' ? label('this computer’s own timer starts it for the next job', 'temporizatorul acestui calculator îl pornește pentru sarcina următoare')
      : wake.trigger === 'file' ? label('another scheduler starts it, from jobs/wake.json', 'alt planificator îl pornește, după jobs/wake.json')
      : wake.trigger} · ${showStamp(wake.at) || label('no job is due', 'nicio sarcină programată')}`;
  const recent = [...arr(recovery, 'recent')].sort((a, b) => String(b.slot).localeCompare(String(a.slot)));
  const renderRow = (row: any, index: number) => {
    const job = jobs.find(item => String(item.id) === String(row.job_id));
    return <li key={`${row.job_id}-${row.slot}-${index}`} style={{fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere'}}>
      {job?.name || label('Unknown job', 'Sarcină necunoscută')} <code>{row.job_id}</code>
      {' · '}<time dateTime={row.slot}>{showStamp(row.slot)}</time>{' · '}{action(row)}
      {row.request_id && <> · {label('request', 'cerere')} <code>{row.request_id}</code></>}
      {row.request_id && <> · {label('request status', 'starea cererii')} {row.status || label('unavailable', 'indisponibilă')}</>}
      {row.run_id != null && <> · {label('run', 'rulare')} <code>#{row.run_id}</code> · {row.run_status
        ? `${label('run outcome', 'rezultatul rulării')} ${row.run_status}`
        : label('run outcome unavailable (history missing)', 'rezultatul rulării indisponibil (istoric lipsă)')}</>}
    </li>;
  };
  return <section role="region" aria-label={label('Scheduler diagnostics', 'Diagnosticarea planificatorului')}
    style={{border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, margin: '8px 0'}}>
    <Row><strong>{label('Scheduler status', 'Starea planificatorului')}</strong>
      <button type="button" className="tool-btn" disabled={loading} onClick={reload} style={{marginLeft: 'auto'}}>
        {label('Refresh scheduler status', 'Actualizează starea planificatorului')}</button></Row>
    {error && <Note c="var(--red)">{label('Refresh failed. Showing cached snapshot only', 'Actualizarea a eșuat. Se afișează doar ultima citire salvată')} · {String(error)}</Note>}
    <Note c={pulse.state === 'fresh' && !error ? undefined : 'var(--amber)'}>
      {label('At snapshot', 'La citire')}: {state}. {label('This panel does not update continuously.', 'Acest panou nu se actualizează continuu.')}
      {' '}{label('Observed by hub', 'Observată de hub')} <time data-snapshot="" dateTime={pulse.observed_at}>{showStamp(pulse.observed_at)}</time>.
    </Note>
    <Note>{label('Last callback', 'Ultimul apel')} {pulse.last_at
        ? <time dateTime={pulse.last_at}>{showStamp(pulse.last_at)}</time> : label('none recorded', 'niciunul înregistrat')}
      {pulse.age_s != null ? ` · ${pulse.age_s}s` : ''}
      {pulse.pid != null ? ` · PID ${pulse.pid}` : ''}</Note>
    {wakes && <Note c={wake.problem ? 'var(--amber)' : undefined}>{label('When the hub is not running', 'Când hub-ul nu rulează')}: {wakes}</Note>}
    {owner && <Note c={owner.expected || (owner.state === 'this_process' && owner.recorded !== false) ? undefined : 'var(--amber)'}>
      {label('Scheduler owner', 'Procesul planificatorului')}: {ownerState}
      {owner.pid != null && <> · {owner.state === 'unowned' ? label('last owner ', 'ultimul proces ') : ''}PID {owner.pid}
        {owner.process_started_at && <>, {label('started', 'pornit')} <time dateTime={owner.process_started_at}>{showStamp(owner.process_started_at)}</time></>}
        {' · '}{ownerProcess}</>}
      {owner.recorded === false && owner.state !== 'unowned' ? ` · ${label('owner record unavailable', 'înregistrarea procesului indisponibilă')}` : ''}
      {owner.beat_at && owner.state !== 'this_process' && <> · {label('last heartbeat', 'ultimul semnal')} <time dateTime={owner.beat_at}>{showStamp(owner.beat_at)}</time></>}
    </Note>}
    <Note>{label('Recovery scan', 'Verificare recuperare')} {scan}
      {recovery?.checked_at ? <> · <time dateTime={recovery.checked_at}>{showStamp(recovery.checked_at)}</time></> : ''}
      {recovery?.failures ? ` · ${recovery.failures} ${label('failures', 'erori')}` : ''}
      {recovery?.more ? ` · ${label('more records not shown', 'există și alte înregistrări')}` : ''}</Note>
    {recent.length > 0 && <ul style={{margin: '4px 0', paddingLeft: 20}}>{recent.slice(0, 3).map(renderRow)}</ul>}
    {recent.length > 3 && <details><summary>{label(`${recent.length - 3} older outcomes`, `${recent.length - 3} rezultate mai vechi`)}</summary>
      <ul style={{margin: '4px 0', paddingLeft: 20}}>{recent.slice(3).map((row, index) => renderRow(row, index + 3))}</ul>
    </details>}
    <Note>{label('Request status and run outcome do not prove delivery.', 'Starea cererii și rezultatul rulării nu dovedesc livrarea.')}</Note>
  </section>;
}

type Delivery = { id: number; job_id: string; run_id: number; target: string; status: string;
  requested?: string | null; resolved_from?: string; route?: string | null;
  revision: string; attempts: number; created_at: string; can_retry: boolean; can_acknowledge: boolean };

const DELIVERY_STATES = defineStrings({
  en: {unsent: 'unsent', held: 'held', unknown: 'unknown', sent: 'sent', acknowledged: 'acknowledged'},
  ro: {unsent: 'netrimis', held: 'în așteptare', unknown: 'incert', sent: 'trimis', acknowledged: 'închis'},
});
const INCIDENT_STATES = defineStrings({
  en: {detected: 'detected', alerted: 'alerted', closed: 'closed'},
  ro: {detected: 'detectat', alerted: 'notificat', closed: 'închis'},
});

function DeliveryReview({ro, jobs}: {ro: boolean; jobs: any[]}) {
  const label = (english: string, romanian: string) => ro ? romanian : english;
  const statusText = (status: string) => (pick(DELIVERY_STATES, ro ? 'ro' : 'en') as Record<string, string>)[status] || status;
  const [includeClosed, setIncludeClosed] = useState(false);
  const [before, setBefore] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [rows, setRows] = useState<Delivery[]>([]);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);
  const [message, setMessage] = useState('');
  const [preview, setPreview] = useState<{id: number; text: string} | null>(null);
  const previewVersion = useRef(0);
  const clearPreview = () => { previewVersion.current++; setPreview(null); };
  useEffect(() => {
    let active = true;
    setLoading(true);
    setNextBefore(null);
    if (before === null) setRows([]);
    const query = new URLSearchParams({limit: '50', open_only: String(!includeClosed)});
    if (before !== null) query.set('before', String(before));
    apiGet(`/api/jobs/deliveries?${query}`, {admin: true}).then((reply: any) => {
      if (!active) return;
      const page = arr(reply, 'deliveries') as Delivery[];
      setRows(old => before === null ? page : [...old, ...page]);
      setNextBefore(typeof reply?.next_before === 'number' ? reply.next_before : null);
      setMessage(old => old.startsWith('Could not load deliveries') || old.startsWith('Nu am putut încărca livrările') ? '' : old);
    }).catch(error => {
      if (active) { setRows([]); setMessage(`${label('Could not load deliveries', 'Nu am putut încărca livrările')} · ${refusalReason(error)}`); }
    })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [includeClosed, before, refresh, ro]);
  const showOutput = async (delivery: Delivery) => {
    if (preview?.id === delivery.id) { clearPreview(); return; }
    clearPreview();
    const version = previewVersion.current;
    setMessage('');
    try {
      const reply = await apiGet(`/api/jobs/deliveries/${delivery.id}`, {admin: true}) as {revision?: string; text?: string};
      if (version !== previewVersion.current) return;
      if (reply.revision !== delivery.revision || typeof reply.text !== 'string') {
        setMessage(label(`Delivery #${delivery.id} changed. Review the refreshed record before opening its output.`,
          `Livrarea #${delivery.id} s-a schimbat. Verifică înregistrarea actualizată înainte de a deschide rezultatul.`));
        setRows([]); setBefore(null); setRefresh(value => value + 1);
        return;
      }
      setPreview({id: delivery.id, text: reply.text});
    } catch (error) {
      if (version === previewVersion.current) setMessage(`${label(`Could not show output for #${delivery.id}`, `Nu am putut afișa rezultatul #${delivery.id}`)} · ${refusalReason(error)}`);
    }
  };
  /* H455: where it went and why that place. The hub writes the place; the reason is one of its codes. */
  const place = (delivery: Delivery) => delivery.route || delivery.target;
  const why = (delivery: Delivery) => ({
    explicit: label('chosen in the job', 'aleasă în job'), default: label('usual channel', 'canalul obișnuit'),
    origin: label('the chat that asked', 'conversația care a cerut'),
    origin_fallback_home: label('home channel, instead of the chat that asked', 'canalul principal, în locul conversației care a cerut'),
    all: label('every connected channel', 'toate canalele conectate'),
  } as Record<string, string>)[delivery.resolved_from || ''] || label('route not recorded', 'ruta nu a fost înregistrată');
  const act = async (delivery: Delivery, action: 'retry' | 'acknowledge') => {
    const prompt = action === 'retry'
      ? label(`Send the original output from run #${delivery.run_id} to ${place(delivery)} once? This does not rerun the job.`,
        `Trimiți o singură dată rezultatul original al rulării #${delivery.run_id} către ${place(delivery)}? Jobul nu va rula din nou.`)
      : delivery.status === 'held'
        ? label(`Cancel held delivery #${delivery.id}? It will not be sent after quiet hours. The saved copy will be discarded; this does not prove arrival.`,
          `Anulezi livrarea în așteptare #${delivery.id}? Nu va fi trimisă după orele de liniște. Copia salvată va fi ștearsă; aceasta nu dovedește primirea.`)
        : label(`Close delivery #${delivery.id} without sending it or proving it arrived? The saved copy will be discarded.`,
          `Închizi livrarea #${delivery.id} fără să o trimiți și fără să confirmi primirea? Copia salvată va fi ștearsă.`);
    if (!window.confirm(prompt)) return;
    clearPreview();
    setBusy(delivery.id);
    setMessage('');
    try {
      const reply = await apiPost(`/api/jobs/deliveries/${delivery.id}`,
        {action, revision: delivery.revision}, {admin: true}) as {delivery?: Delivery};
      setMessage(action === 'retry'
        ? label(`Retry #${delivery.id}: ${reply.delivery?.status || 'status unavailable'}. Check the refreshed record before assuming delivery.`,
          `Reîncercare #${delivery.id}: ${statusText(reply.delivery?.status || 'status indisponibil')}. Verifică înregistrarea actualizată înainte de a considera livrarea reușită.`)
        : label(`Delivery #${delivery.id}: ${reply.delivery?.status || 'status unavailable'}. ${reply.delivery?.status === 'acknowledged' ? 'Closed without sending or proving arrival; saved copy discarded.' : 'Check the refreshed record before assuming it is closed.'}`,
          `Livrarea #${delivery.id}: ${statusText(reply.delivery?.status || 'status indisponibil')}. ${reply.delivery?.status === 'acknowledged' ? 'Închisă fără trimitere și fără dovada primirii; copia salvată a fost ștearsă.' : 'Verifică înregistrarea actualizată înainte de a o considera închisă.'}`));
    } catch (error) {
      setMessage(`${label(`Action refused for #${delivery.id}`, `Acțiune refuzată pentru #${delivery.id}`)} · ${refusalReason(error)}. ${label('Review the refreshed record.', 'Verifică înregistrarea actualizată.')}`);
    } finally {
      setRows([]);
      setBefore(null);
      setRefresh(value => value + 1);
      setBusy(null);
    }
  };
  return <section role="region" aria-label={label('Scheduled delivery review', 'Verificarea livrărilor programate')} style={{padding: '8px 0'}}>
    <Row>
      <strong>{label('Delivery review', 'Verificarea livrărilor')}</strong>
      <label style={{fontSize: 'var(--n-fs-meta)'}}><input type="checkbox" checked={includeClosed}
        onChange={event => { clearPreview(); setMessage(''); setRows([]); setNextBefore(null); setBefore(null); setIncludeClosed(event.target.checked); }} /> {label('Include closed deliveries', 'Include livrările închise')}</label>
      <button type="button" className="tool-btn" onClick={() => {clearPreview(); setRows([]); setMessage(''); setBefore(null); setRefresh(value => value + 1);}}>{label('refresh deliveries', 'actualizează livrările')}</button>
    </Row>
    <Note>{label('Unsent and held deliveries appear here by default. Include closed deliveries to see sent and acknowledged records. An unknown send may still be in flight or unconfirmed; check the destination before closing it.',
      'Livrările netrimise și cele în așteptare apar aici implicit. Include livrările închise pentru a vedea înregistrările trimise și închise. O trimitere incertă poate fi încă în curs sau neconfirmată; verifică destinația înainte de închidere.')}</Note>
    {message && <Note c="var(--amber)"><span role="status">{message}</span></Note>}
    {loading && <Note>{label('loading deliveries…', 'se încarcă livrările…')}</Note>}
    {!loading && rows.length === 0 && !message && <Note>{label('no deliveries in this view', 'nu există livrări în această vizualizare')}</Note>}
    {rows.map(delivery => { const jobName = jobs.find(job => String(job.id) === delivery.job_id)?.name; return <div key={delivery.id} style={{border: '1px solid var(--panel-line)', borderRadius: 4, padding: '4px 6px', marginTop: 4}}>
      <Row>
        <span style={mono}>#{delivery.id}</span>
        <span style={{fontSize: 'var(--n-fs-meta)'}}>{label('job', 'job')} {jobName ? `${jobName} (${delivery.job_id})` : delivery.job_id} · {delivery.run_id < 0 ? label('legacy hold', 'în așteptare din versiunea anterioară') : `${label('run', 'rulare')} #${delivery.run_id}`} · {delivery.resolved_from ? `${place(delivery)} · ${why(delivery)}` : delivery.target}</span>
        <Tag c={delivery.status === 'sent' || delivery.status === 'acknowledged' ? 'var(--ink-2)' : 'var(--amber)'}>{statusText(delivery.status)}</Tag>
        <span style={{fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)'}}>{showStamp(delivery.created_at)} · {delivery.attempts} {label('attempts', 'încercări')}</span>
        {['unsent', 'held', 'unknown'].includes(delivery.status) && <button type="button" className="tool-btn" disabled={loading || busy !== null} onClick={() => void showOutput(delivery)}>{preview?.id === delivery.id ? label(`hide output #${delivery.id}`, `ascunde rezultatul #${delivery.id}`) : label(`show output #${delivery.id}`, `arată rezultatul #${delivery.id}`)}</button>}
        {delivery.can_retry && <button type="button" className="tool-btn" disabled={loading || busy !== null} onClick={() => void act(delivery, 'retry')}>{label(`retry #${delivery.id}`, `reîncearcă #${delivery.id}`)}</button>}
        {delivery.can_acknowledge && <button type="button" className="tool-btn" disabled={loading || busy !== null} onClick={() => void act(delivery, 'acknowledge')}>{label(`acknowledge #${delivery.id}`, `închide #${delivery.id}`)}</button>}
      </Row>
      {preview?.id === delivery.id && <pre style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'inherit'}} aria-label={label(`output for delivery #${delivery.id}`, `rezultatul livrării #${delivery.id}`)}>{preview.text}</pre>}
    </div>; })}
    {nextBefore !== null && <button type="button" className="tool-btn" disabled={loading || busy !== null} onClick={() => {clearPreview(); setBefore(nextBefore);}}>{label('older deliveries', 'livrări mai vechi')}</button>}
  </section>;
}

type JobProposal = {id: string; operation?: 'create' | 'edit' | 'pause' | 'resume' | 'remove' | 'run'; job_id?: string; blueprint: string | null;
  name: string; agent: string; schedule_text: string; cron: string; timezone: string;
  /** 'owner': filled in by the owner in a chat; its result goes to their channel. */
  deliver?: 'owner';
  action: Record<string, unknown>; created_at: string; before?: {name: string; schedule_text: string; delivery?: string[] | null;
    cron: string; action: Record<string, unknown>; options: Record<string, unknown>; enabled: boolean;
    paused_reason: string | null; created_at: string; runnable: boolean}};

/** What the review says of the operations that carry no changed fields, in English and Romanian. */
type Wording = [english: string, romanian: string];
const WEEKDAYS = defineStrings({
  en: {mon: 'mon', tue: 'tue', wed: 'wed', thu: 'thu', fri: 'fri', sat: 'sat', sun: 'sun'},
  ro: {mon: 'lun', tue: 'mar', wed: 'mie', thu: 'joi', fri: 'vin', sat: 'sâm', sun: 'dum'},
});
const OPERATIONS: Record<string, {title: Wording; button: Wording; ask: Wording; after: Wording; note: Wording; done: Wording; again: Wording}> = {
  resume: {title: ['Proposed resume', 'Reluare propusă'], button: ['Resume', 'Reia'],
    ask: ['Resume', 'Reiei'], after: ['Automatic starts resume on the schedule above.', 'Pornirile automate se reiau după programul de mai sus.'],
    note: ['The failure count starts again from zero. Check the pause reason before you resume.', 'Numărul de eșecuri începe din nou de la zero. Verifică motivul pauzei înainte de reluare.'],
    done: ['Resumed', 'Reluată'], again: ['This decision was already applied: resumed', 'Decizia a fost deja aplicată: reluată']},
  remove: {title: ['Proposed removal', 'Ștergere propusă'], button: ['Remove', 'Șterge'],
    ask: ['Permanently remove', 'Ștergi definitiv'], after: ['The job, its saved results and its notes are removed. This cannot be undone.', 'Sarcina, rezultatele salvate și notele ei se șterg. Acțiunea nu poate fi anulată.'],
    note: ['To keep the job without automatic starts, dismiss this and pause it instead.', 'Ca să păstrezi sarcina fără porniri automate, respinge propunerea și pune sarcina în pauză.'],
    done: ['Removed', 'Ștearsă'], again: ['This decision was already applied: removed', 'Decizia a fost deja aplicată: ștearsă']},
  run: {title: ['Proposed run', 'Rulare propusă'], button: ['Run now', 'Rulează acum'],
    ask: ['Run now', 'Rulezi acum'], after: ['Runs once now. The schedule does not change.', 'Rulează o dată acum. Programul nu se schimbă.'],
    note: ['The result goes where the job sends it. Models, tools and scripts can use the network.', 'Rezultatul ajunge acolo unde îl trimite sarcina. Modelele, instrumentele și scripturile pot folosi rețeaua.'],
    done: ['Run requested for', 'Rulare cerută pentru'], again: ['This run was already requested for', 'Rularea a fost deja cerută pentru']},
};

function ProposalReview({ro, proposals, loading, unavailable, reload}: {
  ro: boolean; proposals: JobProposal[]; loading: boolean; unavailable: boolean; reload: () => void;
}) {
  const label = (english: string, romanian: string) => ro ? romanian : english;
  const [busy, setBusy] = useState<string | null>(null);
  const [resolved, setResolved] = useState<string[]>([]);
  const [message, setMessage] = useState('');
  const visible = proposals.filter(proposal => !resolved.includes(proposal.id));
  const describeAction = (action?: Record<string, unknown>) => {
    if (action?.type === 'remind') return String(action.message);
    if (action?.type === 'ask') return `${label('Agent', 'Agent')} · ${action.agent || 'jarvis'}\n${action.prompt || ''}`;
    if (action?.type === 'brief') return action.kind === 'morning'
      ? label('Prepare the morning brief', 'Pregătește rezumatul de dimineață')
      : label('Review the day', 'Pregătește bilanțul zilei');
    return JSON.stringify(action, null, 2);
  };
  const decide = async (proposal: JobProposal, decision: 'accept' | 'dismiss') => {
    if (busy || loading || unavailable) return;
    const plain = OPERATIONS[proposal.operation || ''];
    const say = (wording: Wording) => label(...wording);
    if (decision === 'accept' && !window.confirm(plain
      ? label(`${plain.ask[0]} “${proposal.before?.name}” (${proposal.job_id})? ${plain.after[0]}`,
        `${plain.ask[1]} „${proposal.before?.name}” (${proposal.job_id})? ${plain.after[1]}`)
      : proposal.operation === 'pause'
      ? label(`Pause “${proposal.before?.name}” (${proposal.job_id})? Running work will continue.`,
        `Pui în pauză „${proposal.before?.name}” (${proposal.job_id})? Lucrările aflate în execuție continuă.`)
      : proposal.operation === 'edit'
        ? label(`Apply proposed changes to “${proposal.before?.name}” (${proposal.job_id})? A paused job stays paused.`,
          `Aplici modificările propuse pentru „${proposal.before?.name}” (${proposal.job_id})? O sarcină deja în pauză rămâne în pauză.`)
        : label(`Schedule “${proposal.name}” · ${proposal.schedule_text} (${proposal.timezone})? No immediate first run.`,
          `Programezi „${proposal.name}” · ${proposal.schedule_text} (${proposal.timezone})? Prima rulare va avea loc conform programului.`))) return;
    setBusy(proposal.id);
    setMessage('');
    try {
      const reply = await apiPost(`/api/jobs/proposals/${encodeURIComponent(proposal.id)}`,
        {decision: decision === 'accept' && proposal.before ? proposal.operation : decision}, {admin: true}) as any;
      const matches = !proposal.before || (reply?.operation === proposal.operation
        && (proposal.operation === 'remove' ? reply.job === null : reply?.job?.id === proposal.job_id));
      if (reply?.ok === true && (decision === 'accept' ? matches && (proposal.before || reply.job) : reply.dismissed === true)) {
        setResolved(old => [...old, proposal.id]);
        setMessage(decision === 'accept'
          ? plain ? `${say(reply.replayed ? plain.again : plain.done)} “${proposal.before?.name}” (${proposal.job_id})`
          : proposal.operation === 'edit'
            ? label(`${reply.replayed ? 'This edit decision was already applied' : 'Changes applied'} to “${proposal.before?.name}” (${proposal.job_id})${!reply.replayed && reply.confirmation ? ` · ${reply.confirmation}` : ''}`,
              `${reply.replayed ? 'Această decizie de modificare a fost deja aplicată' : 'Modificări aplicate'} pentru „${proposal.before?.name}” (${proposal.job_id})`)
            : proposal.operation === 'pause'
              ? label(`${reply.replayed ? 'This pause decision was already applied for' : 'Paused'} “${proposal.before?.name}” (${proposal.job_id})${!reply.replayed && reply.confirmation ? ` · ${reply.confirmation}` : ''}`,
                `${reply.replayed ? 'Această decizie de pauză a fost deja aplicată pentru' : 'Pusă în pauză'} „${proposal.before?.name}” (${proposal.job_id})`)
              : label(`${reply.replayed ? 'Already scheduled' : 'Scheduled'} “${proposal.name}” · ${reply.confirmation || `${reply.job.schedule_text || ''} (${reply.job.cron || ''})`}`,
                `${reply.replayed ? 'Deja programată' : 'Programată'} „${proposal.name}” · ${reply.confirmation || `${reply.job.schedule_text || ''} (${reply.job.cron || ''})`}`)
          : proposal.before
            ? label(`Dismissed proposal for “${proposal.before?.name}” (${proposal.job_id}). Job unchanged.`,
              `Propunerea pentru „${proposal.before?.name}” (${proposal.job_id}) a fost respinsă. Sarcina nu s-a schimbat.`)
            : label(`Dismissed “${proposal.name}”. No job was scheduled.`, `Propunerea „${proposal.name}” a fost respinsă. Nu s-a programat nicio sarcină.`));
      } else {
        setMessage(label('Outcome unknown. Review the refreshed proposals and jobs before deciding whether to retry.',
          'Rezultat necunoscut. Verifică propunerile și sarcinile actualizate înainte de a decide dacă reîncerci.'));
      }
    } catch (error: any) {
      setMessage(error?.status === 404 || error?.status === 409
        ? label(`Review the refreshed list · ${error.body?.detail || refusalReason(error)}`,
          `Verifică lista actualizată · ${error.body?.detail || refusalReason(error)}`)
        : error?.status && error.status < 500
          ? label(`Decision refused · ${refusalReason(error)}. Review the refreshed list before deciding again.`,
            `Decizie refuzată · ${refusalReason(error)}. Verifică lista actualizată înainte de a decide din nou.`)
        : label(`Outcome unknown · ${refusalReason(error)}. Review the refreshed proposals and jobs before deciding whether to retry.`,
          `Rezultat necunoscut · ${refusalReason(error)}. Verifică propunerile și sarcinile actualizate înainte de a decide dacă reîncerci.`));
    } finally {
      reload();
      setBusy(null);
    }
  };
  return <section role="region" aria-label={label('Pending automation review', 'Verificarea automatizărilor propuse')}
    style={{border: '1px solid var(--panel-line)', borderRadius: 4, padding: '8px', marginBottom: 8}}>
    <Row><strong>{label('Pending automation review', 'Verificarea automatizărilor propuse')}</strong>
      <button type="button" className="tool-btn" onClick={reload} disabled={loading || busy !== null}>{label('Refresh proposals', 'Actualizează propunerile')}</button></Row>
    {message && <Note c="var(--amber)"><span role="status">{message}</span></Note>}
    {!loading && !unavailable && !visible.length && <Note>{label(
      'No pending proposals. In Chat with tools enabled, try “Propose a reminder to take a break every day at 15:00.” Then refresh this list.',
      'Nu ai propuneri de verificat. În Chat, cu instrumentele activate, încearcă „Propune-mi un memento pentru o pauză în fiecare zi la ora 15.” Apoi actualizează lista.')}</Note>}
    {visible.map(proposal => { const change = !!proposal.before;
      const plain = OPERATIONS[proposal.operation || ''];
      const target = proposal.before?.name || proposal.name;
      const delivery = proposal.before?.delivery;
      return <div key={proposal.id} style={{borderTop: '1px solid var(--panel-line)', paddingTop: 6, marginTop: 6, overflowWrap: 'anywhere'}}>
      <strong>{plain ? label(...plain.title) : change ? label(proposal.operation === 'edit' ? 'Proposed edit' : 'Proposed pause', proposal.operation === 'edit' ? 'Modificare propusă' : 'Pauză propusă') : proposal.name}</strong> · {proposal.deliver === 'owner' ? label('Filled in by you in a chat', 'Completată de tine într-un chat') : <>{label('Proposed by', 'Propusă de')} {proposal.agent}</>}
      {change ? <>
        <div>{label('Job ID', 'ID sarcină')}: <code>{proposal.job_id}</code> · {label('Time zone', 'Fus orar')}: {proposal.timezone}</div>
        <div><strong>{label('Before', 'Înainte')}</strong> · {proposal.before?.name} · {proposal.before?.schedule_text} · <code>{proposal.before?.cron}</code></div>
        <pre aria-label={label(`Current action for ${target}`, `Acțiunea actuală pentru ${target}`)} style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',fontFamily:'inherit'}}>{describeAction(proposal.before?.action)}</pre>
        <div>{label('Enabled', 'Activată')}: {proposal.before?.enabled ? label('yes', 'da') : label('no', 'nu')} · {label('Runnable', 'Poate rula')}: {proposal.before?.runnable ? label('yes', 'da') : label('no', 'nu')} · {label('Pause reason', 'Motivul pauzei')}: {proposal.before?.paused_reason || label('none', 'niciunul')}</div>
        <div>{label('Created', 'Creată')}: {showStamp(proposal.before?.created_at)}</div>
        <div><strong>{label('After', 'După')}</strong> · {proposal.name} · {proposal.schedule_text} · <code>{proposal.cron}</code></div>
        <div>{plain ? label(...plain.after) : proposal.operation === 'pause' ? label('Automatic starts pause.', 'Pornirile automate se suspendă.')
          : proposal.before?.paused_reason ? label('Remains paused.', 'Rămâne în pauză.') : label('Pause state unchanged.', 'Starea pauzei nu se schimbă.')}</div>
        {proposal.operation === 'edit' && <pre aria-label={label(`Proposed action for ${target}`, `Acțiunea propusă pentru ${target}`)} style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',fontFamily:'inherit'}}>{describeAction(proposal.action)}</pre>}
        <div><strong>{label('Result delivery', 'Livrarea rezultatului')}</strong> · {delivery
          ? delivery.join(', ') || label('External delivery off', 'Livrare externă dezactivată')
          : label('Check the action and options below', 'Verifică acțiunea și opțiunile de mai jos')}</div>
        <details>
          <summary>{label('Full action and unchanged settings', 'Acțiunea completă și setările păstrate')}</summary>
          <pre aria-label={label(`Existing options for ${target}`, `Opțiunile existente pentru ${target}`)} style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify({action: proposal.action, options: proposal.before?.options}, null, 2)}</pre>
        </details>
        <Note>{plain ? label(...plain.note) : proposal.operation === 'pause'
          ? label('Queued manual runs can still start. Running work continues and can deliver results.',
            'Rulările manuale din coadă pot porni, iar lucrările deja în execuție continuă și pot livra rezultate.')
          : label('A paused job stays paused. Existing queued work, including a pending first run, can still run. Models, tools and scripts can also use the network.',
            'O sarcină deja în pauză rămâne în pauză. Rulările din coadă pot porni, inclusiv o primă rulare. Modelele, instrumentele și scripturile pot folosi rețeaua.')}</Note>
        <div>{label('Proposal reference', 'Identificatorul propunerii')}: {showStamp(proposal.created_at)} · {proposal.id}</div>
      </> : <>
        <div>{proposal.schedule_text} · {proposal.timezone}</div>
        <code>{proposal.cron}</code>
        {proposal.action.type === 'ask' && <div>{label('Run with', 'Agentul care va executa sarcina')} <strong>{String(proposal.action.agent)}</strong></div>}
        <pre aria-label={label(`Action for ${proposal.name}`, `Acțiunea pentru ${proposal.name}`)}
          style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'inherit', borderLeft: '2px solid currentColor', paddingLeft: 8, margin: '6px 0'}}>
        {proposal.action.type === 'ask' ? String(proposal.action.prompt) : describeAction(proposal.action)}
        </pre>
        <details>
          <summary>{label('Template and reference', 'Șablon și identificator')}</summary>
          <div>{proposal.blueprint} · {showStamp(proposal.created_at)} · {proposal.id}</div>
        </details>
        <Note>{proposal.deliver === 'owner'
          ? label('Accepting schedules this task with no immediate first run. Results go to your owner channel. Agent tasks can use enabled models and tools.',
            'Acceptarea programează sarcina fără o primă rulare imediată. Rezultatele ajung în canalul tău. Agentul poate folosi modelele și instrumentele activate.')
          : label('Accepting schedules this task with no immediate first run. Results stay in Jobs. Agent tasks can use enabled models and tools.',
          'Acceptarea programează sarcina fără o primă rulare imediată. Rezultatele rămân în Nerva. Agentul poate folosi modelele și instrumentele activate.')}</Note>
      </>}
      <Row>
        <button type="button" className="tool-btn" disabled={loading || unavailable || busy !== null} onClick={() => void decide(proposal, 'accept')}>{plain
          ? `${label(...plain.button)} ${target}` : change
          ? proposal.operation === 'pause' ? label(`Pause ${target}`, `Pune în pauză ${target}`) : label(`Apply changes to ${target}`, `Aplică modificările pentru ${target}`)
          : label(`Accept ${proposal.name}`, `Acceptă ${proposal.name}`)}</button>
        <button type="button" className="tool-btn" disabled={loading || unavailable || busy !== null} onClick={() => void decide(proposal, 'dismiss')}>{label(`Dismiss ${change ? target : proposal.name}`, `Respinge ${change ? target : proposal.name}`)}</button>
      </Row>
    </div>; })}
  </section>;
}

/** One input per field, drawn from its type alone. `values` holds what the owner changed, or what a
 *  link or suggestion filled in once `readFormValues` put it in the form the inputs can show. No
 *  input cuts a long text: the hub refuses it and names the limit. */
function BlueprintForm({blueprint, values, onChange, ro}: {
  blueprint: Blueprint; values: FormValues; onChange: (values: FormValues) => void; ro: boolean;
}) {
  const label = (english: string, romanian: string) => ro ? romanian : english;
  // The owner's own words and the time and days inputs are two ways to say one schedule.
  const own = String(values.schedule_text ?? '').trim() !== '';
  const set = (field: BlueprintField, value: string | number) => {
    const next = {...values, [field.key]: value};
    if (field.key === 'schedule_text' && String(value).trim()) { delete next.time; delete next.days; }
    if (field.type === 'time' || field.type === 'weekdays') delete next.schedule_text;
    onChange(next);
  };
  const wide = {...inpS, width: '100%'};
  return <>{fieldsOf(blueprint).map(field => {
    const given = values[field.key];
    if (field.key === 'schedule_text') return <input key={field.key} aria-label="when" value={String(given ?? '')}
      onChange={ev => set(field, ev.target.value)} placeholder={`${label('when (default:', 'când (implicit:')} ${blueprint.schedule_text})`} style={wide} />;
    if (field.type === 'time') return <label key={field.key}>{label('Time of day', 'Ora')} <input aria-label={field.key} type="time" style={inpS}
      value={String(given ?? (own ? '' : field.default ?? ''))} onChange={ev => set(field, ev.target.value)} /></label>;
    if (field.type === 'weekdays') {
      const picked = String(given ?? (own ? '' : field.default ?? '')).split(',');
      const names = pick(WEEKDAYS, ro ? 'ro' : 'en') as Record<string, string>;
      const days = field.options || [];
      return <div key={field.key} role="group" aria-label={field.key} style={{display: 'flex', gap: 4, flexWrap: 'wrap'}}>
        {days.map(day => <button key={day} type="button" className="tool-btn" aria-pressed={picked.includes(day)}
          onClick={() => set(field, days.filter(d => (d === day) !== picked.includes(d)).join(','))}>{names[day] || day}</button>)}
      </div>;
    }
    if (field.type === 'enum') return <label key={field.key}>{fieldLabel(field, blueprint, ro)} <select aria-label={field.key} style={inpS}
      value={String(given ?? field.default ?? '')} onChange={ev => set(field, ev.target.value)}>
      {(field.options || []).map(option => <option key={option} value={option}>{optionWord(option, ro)}</option>)}</select></label>;
    if (field.type === 'number') return <label key={field.key}>{fieldLabel(field, blueprint, ro)}<input aria-label={field.key} type="number" min={field.minimum}
      required={field.required} style={inpS} value={given ?? field.default ?? ''} onChange={ev => set(field, ev.target.value === '' ? '' : Number(ev.target.value))} /></label>;
    // Every line has its rows: an end below the edge of the box would be sent without being seen.
    const rows = String(given ?? field.default ?? '').split('\n').reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / 50)), 0);
    return <label key={field.key}>{fieldLabel(field, blueprint, ro)}<textarea aria-label={field.key} required={field.required}
      rows={rows} style={wide} value={String(given ?? field.default ?? '')} onChange={ev => set(field, ev.target.value)} /></label>;
  })}</>;
}

type JobSuggestion = {key: string; blueprint: string; params: Record<string, unknown>; name: string; schedule_text: string; cron: string;
  timezone: string; action: Record<string, unknown>; revision: string; delivery: JobTarget[]};

function SuggestedAutomations({ro, jobCount, onEdit, reloadJobs}: {ro: boolean; jobCount: number; onEdit: (s: JobSuggestion) => void; reloadJobs: () => void}) {
  const label = (english: string, romanian: string) => ro ? romanian : english;
  const {d, e, loading, reload} = useApi('/api/jobs/suggestions', true, true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const rows = arr(d, 'suggestions') as JobSuggestion[];
  // A job scheduled anywhere can answer a suggestion.
  const seen = useRef(jobCount);
  useEffect(() => { if (seen.current !== jobCount) { seen.current = jobCount; reload(); } }, [jobCount, reload]);
  const decide = async (row: JobSuggestion, decision: 'accept' | 'dismiss') => {
    setBusy(true);
    setMessage('');
    try {
      const reply = await apiPost(`/api/jobs/suggestions/${encodeURIComponent(row.key)}`,
        decision === 'accept' ? {decision, revision: row.revision} : {decision}, {admin: true}) as any;
      setMessage(decision === 'dismiss'
        ? label(`Dismissed “${row.name}”. It will not be suggested again.`, `„${row.name}” a fost respinsă. Nu va mai fi sugerată.`)
        : reply?.replayed
          ? label(`“${row.name}” was already scheduled as job ${reply.job?.id}. Nothing new was created.`,
            `„${row.name}” era deja programată ca sarcina ${reply.job?.id}. Nu s-a creat nimic nou.`)
          : label(`Scheduled “${row.name}” · ${reply?.confirmation || ''}`, `Programată „${row.name}” · ${reply?.confirmation || ''}`));
    } catch (error: any) {
      setMessage(error?.status && error.status < 500 ? `${label('Refused', 'Refuzat')} · ${error.body?.detail || refusalReason(error)}`
        : label('Outcome unknown. Accepting again is safe: one suggestion makes one job.',
          'Rezultat necunoscut. Poți accepta din nou: o sugestie creează o singură sarcină.'));
    } finally {
      setBusy(false);
      reload();
      reloadJobs();
    }
  };
  if ((e || !rows.length) && !message) return null;
  return <section role="region" aria-label={label('Suggested automations', 'Automatizări sugerate')}
    style={{border: '1px solid var(--panel-line)', borderRadius: 4, padding: 8, marginBottom: 8}}>
    <strong>{label('Suggested automations', 'Automatizări sugerate')}</strong>
    <Note>{label('Nothing runs until you accept one. A dismissed suggestion does not come back.',
      'Nimic nu rulează până nu accepți. O sugestie respinsă nu mai apare.')}</Note>
    {message && <Note c="var(--amber)"><span role="status">{message}</span></Note>}
    {rows.map(row => <div key={row.key} style={{borderTop: '1px solid var(--panel-line)', paddingTop: 6, marginTop: 6, overflowWrap: 'anywhere'}}>
      <strong>{row.name}</strong> · {row.schedule_text} · {row.timezone}
      <div style={{whiteSpace: 'pre-wrap'}}>{row.action.type === 'ask' ? `${row.action.agent}: ${row.action.prompt}`
        : row.action.type === 'remind' ? String(row.action.message)
        : row.action.kind === 'morning' ? label('Prepare the morning brief', 'Pregătește rezumatul de dimineață')
        : label('Review the day', 'Pregătește bilanțul zilei')}</div>
      <Note>{label('Result goes to', 'Rezultatul ajunge la')}: {(row.delivery || []).map(target =>
        target.label + (target.ready ? '' : ` (${label('not ready', 'indisponibil')}: ${target.reason || '?'})`)).join(', ') || label('run history', 'istoricul rulărilor')}
        {row.action.type === 'ask' && ` · ${label('Uses the enabled models and tools.', 'Folosește modelele și instrumentele activate.')}`}</Note>
      <Row>
        <button type="button" className="tool-btn" disabled={busy || loading} onClick={() => void decide(row, 'accept')}>{label(`Accept ${row.name}`, `Acceptă ${row.name}`)}</button>
        <button type="button" className="tool-btn" disabled={busy || loading} onClick={() => onEdit(row)}>{label(`Change ${row.name} first`, `Modifică întâi ${row.name}`)}</button>
        <button type="button" className="tool-btn" disabled={busy || loading} onClick={() => void decide(row, 'dismiss')}>{label(`Dismiss ${row.name}`, `Respinge ${row.name}`)}</button>
      </Row>
    </div>)}
  </section>;
}

export function JobsPanel() {
  const appearance = useAppearanceContext();
  const romanian = useRomanian();
  const ro = appearance?.preferences?.language ? appearance.preferences.language === 'ro' : romanian;
  const t = inTwo(ro);
  const { d, e, loading, reload: reloadJobs } = useApi(JOBS_PATH, true, true);
  const bp = useApi(BLUEPRINTS_PATH, true, true);
  const toolCatalog = useApi('/api/jobs/doctor', true, true);
  const reloadDoctor = toolCatalog.reload;
  const places = [...arr(toolCatalog.d, 'delivery_targets'), ...arr(toolCatalog.d, 'delivery_routes')];
  const reload = React.useCallback(() => {
    reloadJobs();
    reloadDoctor();
  }, [reloadJobs, reloadDoctor]);
  const jobs: any[] = arr(d, 'jobs');
  const proposals = [...arr(d, 'proposals'), ...arr(d, 'change_proposals'), ...arr(d, 'operation_proposals')] as JobProposal[];
  const scheduler: any = (d && (d as any).scheduler) || null;
  const blueprints = React.useMemo(() => arr(bp.d, 'blueprints') as Blueprint[], [bp.d]);

  const [diagnostic,setDiagnosticText] = useState('');
  // The diagnostic slot holds the hub's JSON (doctor, tick) or a sentence (a refusal, an
  // acknowledgement); the JSON keeps the identifier face, a sentence the interface face.
  const [diagnosticJson,setDiagnosticJson] = useState(false);
  const setDiagnostic = (text: string, json = false) => { setDiagnosticText(text); setDiagnosticJson(json); };
  const [incidentRows, setIncidentRows] = useState<any[] | null>(null);
  const [incidentBusy, setIncidentBusy] = useState(false);
  const incidentBusyRef = useRef(false);
  const incidentReadRef = useRef(0);
  const refreshIncidents = async () => {
    const read = ++incidentReadRef.current;
    const reply = await apiGet('/api/jobs/incidents', {admin:true}) as {incidents?: unknown};
    if (!Array.isArray(reply?.incidents)) throw new Error('Incident list unavailable');
    if (read !== incidentReadRef.current) return null;
    setIncidentRows(reply.incidents);
    return reply.incidents as any[];
  };
  const acknowledgeIncident = async (inc: any) => {
    if (incidentBusyRef.current) return;
    incidentBusyRef.current = true;
    setIncidentBusy(true);
    let refusal = '';
    try {
      try {
        await apiPost(`/api/jobs/incidents/${encodeURIComponent(String(inc.id))}/ack`, {}, {admin:true});
      } catch (error) {
        refusal = refusalReason(error);
      }
      const rows = await refreshIncidents();
      const current = rows?.find(row => String(row?.id) === String(inc.id) && String(row?.job_id) === String(inc.job_id));
      setDiagnostic(current?.state === 'closed'
        ? (ro ? `Incidentul #${inc.id} a fost confirmat ca închis. Confirmarea nu repară și nu reia sarcina.`
          : `acknowledged incident #${inc.id}. Acknowledgment does not fix or resume the job.`)
        : (ro ? `Incidentul #${inc.id} ${current ? 'este încă deschis' : 'nu a putut fi confirmat în lista curentă'}. ${refusal ? `Refuz: ${refusal}. ` : ''}Actualizează incidentele pentru a verifica starea.`
          : `Incident #${inc.id} ${current ? 'is still open' : 'could not be confirmed in the current list'}. ${refusal ? `Refused: ${refusal}. ` : ''}Refresh incidents to check its state.`));
    } catch (error) {
      setDiagnostic(ro ? `Starea incidentului #${inc.id} nu a putut fi confirmată (${refusal || refusalReason(error)}). Actualizează incidentele pentru a verifica starea.`
        : `Incident #${inc.id} outcome could not be confirmed (${refusal || refusalReason(error)}). Refresh incidents to check its state.`);
    } finally {
      incidentBusyRef.current = false;
      setIncidentBusy(false);
    }
  };
  const [recentRuns, setRecentRuns] = useState(false);
  const [showDeliveries, setShowDeliveries] = useState(false);
  const [inboxRows, setInboxRows] = useState<any[] | null>(null);
  const [inboxUnreadCount, setInboxUnreadCount] = useState<number | null>(null);
  const unreadCount = inboxUnreadCount !== null
    ? inboxUnreadCount
    : (typeof (d as any)?.unread_inbox_count === 'number' ? Number((d as any).unread_inbox_count) : 0);
  const [notes,setNotes] = useState<Record<string,string>>({});
  const [kvEntries, setKvEntries] = useState<Record<string, { key: string; value: string }[] | null>>({});
  const [kvDraft, setKvDraft] = useState<Record<string, { key: string; value: string }>>({});
  const [custom,setCustom] = useState(false);
  const [typed,setTyped] = useState<FormValues>({});
  const [options,setOptions] = useState<JobOptions>({});
  const [blueprint, setBlueprint] = useState('');
  const [filledFrom, setFilledFrom] = useState<'link' | 'suggestion' | null>(null);
  const formRef = useRef<HTMLDivElement>(null);
  const [note, setNote] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const [creationRecovery, setCreationRecovery] = useState<{digest: string; key: string; custom: boolean} | null>(null);
  const [runNote, setRunNote] = useState<Record<string, string>>({});
  const [receipts,setReceipts] = useState<Record<string,RunReceipt>>({});
  useEffect(() => {
    const restored = arr(d, 'requests') as RunReceipt[];
    if (restored.length) setReceipts(old => {
      const next = {...old};
      for (const receipt of restored) {
        if (!receipt) continue;
        const prior = next[receipt.job_id];
        if (!prior || (prior.id !== receipt.id && !pendingReceipt(prior) && pendingReceipt(receipt)
          && Date.parse(receipt.created_at || '') > Date.parse(prior.created_at || ''))) {
          next[receipt.job_id] = receipt;
        }
      }
      return next;
    });
  }, [d]);
  const pollKey = JSON.stringify(Object.values(receipts).map(r => [r.id,pendingReceipt(r)]));
  useEffect(() => {
    let closed = false;
    let polling = false;
    const active = Object.values(receipts).filter(pendingReceipt);
    const poll = async () => {
      if (closed || polling) return;
      polling = true;
      for (const receipt of active) {
        try {
          const reply = await apiGet(`${JOBS_PATH}/${encodeURIComponent(receipt.job_id)}/requests/${encodeURIComponent(receipt.id)}`, {admin:true}) as {request:RunReceipt};
          if (!closed && reply.request) setReceipts(old => old[receipt.job_id]?.id === receipt.id
            ? {...old,[receipt.job_id]:reply.request} : old);
        } catch (error) {
          if (!closed) setRunNote(old => ({...old,[receipt.job_id]:`${t('status unavailable', 'stare indisponibilă')} · ${refusalReason(error)}`}));
        }
      }
      polling = false;
    };
    if (active.length) void poll();
    const timer = active.length ? window.setInterval(() => void poll(), 2500) : undefined;
    return () => {closed = true; if (timer !== undefined) window.clearInterval(timer);};
  }, [pollKey]);
  useEffect(() => {
    setRunNote(old => ({...old,...Object.fromEntries(Object.values(receipts).map(r => [r.job_id,receiptText(r, ro)]))}));
  }, [receipts, ro]);
  const [runs, setRuns] = useState<Record<string, boolean>>({});
  // H378 — a model pin the hub's selection guards ask about opens a confirmation; confirming
  // sends the same request again with the owner's flags.
  const guard = useSelectionGuard();
  const [editing, setEditing] = useState<Record<string, { name: string; when: string; action: string; options: JobOptions } | null>>({});

  const chosen = blueprints.find((b) => b.id === blueprint) || null;
  const choose = (id: string, values: FormValues = {}, from: 'link' | 'suggestion' | null = null) => {
    setBlueprint(id); setTyped(values); setFilledFrom(from);
    // Delivery and other options left over from another form must not ride along unseen.
    if (from) { setOptions({}); setNote(null); setTimeout(() => formRef.current?.scrollIntoView?.({block: 'nearest'}), 0); }
  };
  const edit = (row: JobSuggestion) => {
    const found = blueprints.find(b => b.id === row.blueprint);
    if (!found) { setNote(refusal(t('The form is not loaded yet. Try again.', 'Formularul nu s-a încărcat încă. Încearcă din nou.'))); return; }
    try {
      choose(row.blueprint, readFormValues(found, Object.entries(row.params).map(([key, value]) => [key, String(value)])), 'suggestion');
    } catch (error) {
      setNote(refusal(`${(error as Error).message}. ${t('Nothing was filled in.', 'Nu s-a completat nimic.')}`));
    }
  };
  // A blueprint link fills in the form and stops there: only the owner's click on arm schedules.
  useEffect(() => {
    if (!blueprints.length) return;
    const read = () => {
      const link = readBlueprintLink(window.location.hash, blueprints);
      if (!link) return;
      if ('error' in link) setNote(refusal(`${link.error}. ${t('Nothing was filled in.', 'Nu s-a completat nimic.')}`));
      else choose(link.id, link.values, 'link');
      history.replaceState(history.state, '', window.location.pathname + window.location.search);
    };
    read();
    window.addEventListener('hashchange', read);
    return () => window.removeEventListener('hashchange', read);
  }, [blueprints]);

  const submitCreate = async (body: Record<string, unknown>, done: (reply: any) => void, flags: GuardFlags = {}) => {
    if (creatingRef.current) return;
    creatingRef.current = true;
    setCreating(true);
    let digest: string;
    let key: string;
    try {
      digest = await creationDigest(body);
      key = creationKey(digest);
    } catch (error) {
      setNote(refusal(`${t('Could not save a retry key. The job was not sent.', 'Nu s-a putut salva o cheie de reîncercare. Sarcina nu a fost trimisă.')} ${String(error)}`));
      creatingRef.current = false;
      setCreating(false);
      return;
    }
    try {
      const reply = await apiPost(JOBS_PATH, {...body, ...flags}, {admin:true, idempotencyKey:key});
      let cleanupFailed = false;
      try { clearCreationKey(digest, key); } catch { cleanupFailed = true; }
      setCreationRecovery(null);
      done(reply);
      if (cleanupFailed) setNote(`${armNote(reply, ro)} · ${t('browser retry record could not be cleared; identical new creation may replay this job', 'evidența reîncercării nu a putut fi ștearsă din browser; o creare identică poate întoarce aceeași sarcină')}`);
    } catch (error: any) {
      if (guardRefusal(error)) {
        guard.catchGuard((confirmed) => submitCreate(body, done, confirmed), (err) => setNote(refusal(refusalReason(err))))(error);
      } else if (error?.status === 409 && ['job_creation_deleted','job_creation_incomplete','idempotency_key_reused'].includes(error?.body?.error)) {
        const detail = error.body.detail || error.body.error;
        setNote(refusal(`${detail}${error.body.job_id ? ` · job ${error.body.job_id}` : ''}. ${t('Retry checks this same attempt; start a new creation only if you intend another job.', 'Reîncercarea verifică aceeași cerere; începe o creare nouă doar dacă vrei altă sarcină.')}`));
        setCreationRecovery({digest, key, custom});
      } else if (error?.status === 400 && error?.body?.error === 'invalid_idempotency_key') {
        setCreationRecovery(null);
        setNote(refusal(error.body.detail || error.body.error));
      } else {
        setCreationRecovery(null);
        setNote(error?.status && error.status < 500
          ? refusal(refusalReason(error))
          : `${t('Outcome unknown', 'Rezultat necunoscut')} · ${error?.status ? refusalReason(error) : String(error)}. ${t('Retry the same details to check safely.', 'Reîncearcă cu aceleași date ca să verifici în siguranță.')}`);
      }
    } finally {
      creatingRef.current = false;
      setCreating(false);
    }
  };

  const recovery = creationRecovery && creationRecovery.custom === custom &&
    <button type="button" className="tool-btn" disabled={creating} onClick={() => {
      try {
        clearCreationKey(creationRecovery.digest, creationRecovery.key);
        setCreationRecovery(null);
        setNote(t('New creation ready. Review the details and submit again to schedule it.', 'Poți crea din nou. Verifică datele și trimite iar ca s-o programezi.'));
      } catch {
        setNote(t('Browser storage unavailable. The attempt was not reset.', 'Memoria browserului nu este disponibilă. Cererea nu a fost resetată.'));
      }
    }}>{t('start a new creation', 'începe o creare nouă')}</button>;

  const arm = () => {
    if (!chosen) { setNote(t('pick a blueprint first', 'alege întâi un șablon')); return; }
    // Only what was changed or filled in; the hub has the same defaults. An emptied time or day
    // list is sent as it is, so the hub refuses it instead of using the default.
    const p: FormValues = {};
    for (const field of fieldsOf(chosen)) {
      const value = typed[field.key];
      const trimmed = typeof value === 'string' && field.type === 'text' ? value.trim() : value;
      if (trimmed === undefined || (trimmed === '' && field.default == null)) continue;
      if (trimmed === '' && field.key === 'schedule_text') continue;
      p[field.key] = trimmed;
    }
    setNote(null);
    // Governed effect on the owner's behalf: MUST carry onErr so a 422 (a schedule that fires
    // too often, a blueprint missing its message) is printed, not swallowed.
    const body = { blueprint: chosen.id, params: p, ...(Object.keys(options).length ? {options} : {}) };
    void submitCreate(body, (r: any) => { setNote(armNote(r, ro)); setTyped({}); setFilledFrom(null); reload(); });
  };
  const createCustom = (body: Record<string, unknown>) => {
    void submitCreate(body, (r: any) => { setNote(armNote(r, ro)); setCustom(false); reload(); });
  };

  const drive = (id: string, op: 'run' | 'pause' | 'resume') =>
    actA(`${JOBS_PATH}/${encodeURIComponent(id)}/${op}`, {},
      (r: any) => {
        if (op === 'run') {
          if (r?.request) setReceipts(old => ({...old,[id]:r.request}));
          const run = r?.run || {};
          if (!r?.request) setRunNote((m) => ({ ...m, [id]: `${statusWord(run.status || '?', ro)} · ${summaryWords(run.summary || '', ro)}` }));
        }
        if (op === 'resume' && incidentReadRef.current > 0) {
          setIncidentRows(null);
          setDiagnostic(ro ? 'Se actualizează incidentele după reluare…' : 'Refreshing incidents after resume…');
          void refreshIncidents().then(rows => { if (rows) setDiagnostic(ro ? 'Incidentele au fost actualizate după reluare.' : 'Incidents refreshed after resume.'); })
            .catch(error => setDiagnostic(ro
              ? `Starea incidentelor după reluare nu este disponibilă (${refusalReason(error)}). Actualizează incidentele.`
              : `Incident status after resume is unavailable (${refusalReason(error)}). Refresh incidents.`));
        }
        reload();
      },
      (err: any) => setRunNote((m) => ({ ...m, [id]: refusal(refusalReason(err)) })));

  const remove = (id: string, name: string) => {
    if (!window.confirm(ro ? `Ștergi sarcina „${name}” (${id})?` : `Delete scheduled job “${name}” (${id})?`)) return;
    apiDelete(`${JOBS_PATH}/${encodeURIComponent(id)}`, { admin: true })
      .then(() => { reload(); })
      .catch((err: any) => setRunNote((m) => ({ ...m, [id]: refusal(refusalReason(err)) })));
  };

  // An edit is only real once the scheduler re-arms, which the backend does; the panel
  // re-reads afterwards so the row shows the cron the job will actually fire on, never the
  // text the owner just typed.
  const openEdit = (job: any) => {
    const id = String(job.id);
    setNotes(m=>({...m,[id]:job.notepad || ''}));
    setEditing((m) => ({ ...m, [id]: m[id] ? null : { name: job.name || '', when: job.schedule_text || '', action: JSON.stringify(job.action, null, 2), options: job.options || {} } }));
  };

  const saveEdit = (id: string) => {
    const draft = editing[id];
    if (!draft) return;
    const body: Record<string, unknown> = {options:draft.options};
    try { body.action=JSON.parse(draft.action); } catch { setRunNote(m=>({...m,[id]:refusal(t('invalid action JSON', 'JSON-ul acțiunii nu este valid'))})); return; }
    if (draft.name.trim()) body.name = draft.name.trim();
    if (draft.when.trim()) body.schedule_text = draft.when.trim();
    if (!Object.keys(body).length) { setRunNote((m) => ({ ...m, [id]: t('nothing to change', 'nimic de schimbat') })); return; }
    const send = (flags: GuardFlags = {}) => apiPatch(`${JOBS_PATH}/${encodeURIComponent(id)}`, { ...body, ...flags }, { admin: true })
      .then((r: any) => {
        setEditing((m) => ({ ...m, [id]: null }));
        setRunNote((m) => ({ ...m, [id]: `${t('edited', 'modificată')} · ${r?.job?.schedule_text || ''} (${r?.job?.one_shot ? onceAt(r.job, ro) : r?.job?.cron || ''})` }));
        reload();
      })
      .catch(guard.catchGuard(send, (err: any) => setRunNote((m) => ({ ...m, [id]: refusal(refusalReason(err, t('could not edit the job', 'sarcina nu a putut fi modificată'))) }))));
    send();
  };

  const showRuns = (id: string) => setRuns(current => ({...current, [id]: !current[id]}));

  const alive = scheduler ? scheduler.alive === true : null;
  const doctor: any = toolCatalog.d;
  const checkedProblems = !toolCatalog.loading && !toolCatalog.e && Array.isArray(doctor?.problems)
    ? doctor.problems as {job_id: string | null; code: string; reason: string}[] : null;
  const blocks = ['model_unavailable', 'delivery_unavailable', 'script_unavailable', 'script_required', 'workdir_unavailable',
    'toolsets_unavailable', 'intake_unavailable', 'config_invalid'];
  const issueHelp = (code: string) => {
    if (code === 'model_unavailable') return ro
      ? 'Execuția va fi blocată înainte de pornire dacă problema persistă. În Edit verifică modelul și furnizorul, încarcă modelul ales sau alege unul disponibil, apoi verifică din nou.'
      : 'Execution will be blocked before it starts if this remains unresolved. In Edit, check the model and provider, load the chosen model or choose an available one, then recheck.';
    if (code === 'delivery_unavailable') return ro
      ? 'Execuția va fi blocată înainte de pornire dacă problema persistă. Verifică destinația de livrare și conexiunea canalului, corectează acțiunea sau opțiunile în Edit, apoi verifică din nou.'
      : 'Execution will be blocked before it starts if this remains unresolved. Check the delivery target and channel connection, correct the action or options in Edit, then recheck.';
    if (code === 'intake_unavailable') return ro
      ? 'Execuția va fi blocată înainte de pornire dacă problema persistă. Activează ce indică motivul, repornește hub-ul, apoi verifică din nou.'
      : 'Execution will be blocked before it starts if this remains unresolved. Turn on what the reason names, restart the hub, then recheck.';
    if (blocks.includes(code)) return ro
      ? 'Execuția va fi blocată înainte de pornire dacă problema persistă. Refă fișierul, dosarul sau uneltele numite ori corectează sarcina în Edit, apoi verifică din nou.'
      : 'Execution will be blocked before it starts if this remains unresolved. Restore the named file, folder or tools, or correct the job in Edit, then recheck.';
    if (code === 'channel_unavailable') return ro
      ? 'Avertizare privind livrarea. Conectează canalul sau schimbă destinația în Edit, apoi verifică din nou. Unele livrări pot fi parțiale sau amânate.'
      : 'Advisory delivery warning. Connect the channel or change the target in Edit, then recheck. Some delivery may be partial or deferred.';
    if (code === 'last_run_failed') return ro
      ? 'Acesta este rezultatul anterior. După remediere, verifică dacă mai există blocaje și reia sarcina când ești pregătit.'
      : 'This is the previous result. After repair, check for remaining blockers and resume when ready.';
    return null;
  };
  const nextRuns = alive && !e && (!scheduler?.pulse || scheduler.pulse.state === 'fresh') ? scheduler.next_runs : null;
  useEffect(() => {
    if (!nextRuns) return;
    const now = Date.now();
    const next = Math.min(...Object.values(nextRuns as Record<string, string>)
      .map(value => Date.parse(value)).filter(time => time > now));
    if (!Number.isFinite(next)) return;
    // Recheck just after the next slot. Long schedules exceed the browser timer limit.
    const timer = window.setTimeout(reload, Math.min(next - now + 1000, 86_400_000));
    return () => window.clearTimeout(timer);
  }, [nextRuns, reload]);

  return (
    <Card title={t('SCHEDULED JOBS', 'SARCINI PROGRAMATE')} sub={jobs.length} onReload={reload}>
      <State e={e} loading={loading} n={jobs.length + proposals.length} />
      <section role="region" aria-label={ro ? 'Pregătirea sarcinilor programate' : 'Scheduled job readiness'}
        style={{border:'1px solid var(--panel-line)',borderRadius:4,padding:8,margin:'8px 0'}}>
        <Row><strong>{ro ? 'Pregătirea sarcinilor' : 'Job readiness'}</strong>
          <button type="button" className="tool-btn" disabled={toolCatalog.loading} onClick={reload} style={{marginLeft:'auto'}}>
            {ro ? 'Verifică din nou pregătirea' : 'Recheck job readiness'}</button></Row>
        {checkedProblems === null ? <Note c="var(--amber)">{toolCatalog.loading
          ? (ro ? 'Se verifică pregătirea. Starea actuală rămâne necunoscută.' : 'Checking readiness. Current state is unknown.')
          : (ro ? `Pregătirea nu este disponibilă${toolCatalog.e ? `: ${toolCatalog.e}` : ''}. Verifică din nou.`
            : `Readiness unavailable${toolCatalog.e ? `: ${toolCatalog.e}` : ''}. Recheck.`)}</Note>
          : <>
            <Note>{ro ? 'Rezultat la ultima verificare' : 'Snapshot at last check'}{doctor?.checked_at ? <> · <time dateTime={doctor.checked_at}>{showStamp(doctor.checked_at)}</time></> : ''}. {ro ? 'Nu se actualizează continuu.' : 'This does not update continuously.'}</Note>
            {checkedProblems.length === 0 ? <Note>{ro ? 'Nu au fost raportate probleme ale sarcinilor la această verificare. Starea poate să se schimbe.' : 'No job issues reported at this check. Conditions can change.'}</Note>
              : <ul style={{margin:'4px 0',paddingLeft:20}}>{checkedProblems.map((problem, index) => {
                const job = jobs.find(item => String(item.id) === String(problem.job_id));
                return <li key={`${problem.job_id}-${problem.code}-${index}`} style={{overflowWrap:'anywhere',marginBottom:6}}>
                  <strong>{problem.job_id == null ? (ro ? 'Planificator' : 'Scheduler') : `${job?.name || (ro ? 'Sarcină' : 'Job')} (${problem.job_id})`}</strong>
                  {' · '}{String(problem.code || 'issue').replace(/_/g, ' ')}{' · '}{problem.reason}
                  <Note c={blocks.includes(problem.code) ? 'var(--red)' : 'var(--amber)'}>{issueHelp(problem.code)}</Note>
                </li>;
              })}</ul>}
          </>}
      </section>
      <SchedulerDiagnostics scheduler={scheduler} jobs={jobs} ro={ro} error={e} loading={loading} reload={reload} />
      {(d || loading) && <ProposalReview ro={ro} proposals={proposals} loading={loading} unavailable={!!e} reload={reload} />}
      {!e && <SuggestedAutomations jobCount={jobs.length} ro={ro} reloadJobs={reload} onEdit={edit} />}
      <div style={{display:'flex',gap:6,flexWrap:'wrap'}}>
        <button className="tool-btn" onClick={()=>apiGet('/api/jobs/doctor',{admin:true}).then(r=>{incidentReadRef.current++;setIncidentRows(null);setDiagnostic(JSON.stringify(r,null,2),true);}).catch(e=>setDiagnostic(refusalReason(e)))}>{t('doctor', 'verificare')}</button>
        <button type="button" className="tool-btn" aria-busy={incidentBusy} disabled={incidentBusy} onClick={()=>void refreshIncidents().then(rows=>{if (rows) setDiagnostic(rows.length?'':(ro?'niciun incident înregistrat':'no recorded incidents'));}).catch(error=>setDiagnostic(ro?`Nu s-au putut actualiza incidentele: ${refusalReason(error)}`:`Could not refresh incidents: ${refusalReason(error)}`))}>{ro?'incidente':'incidents'}</button>
        <button className="tool-btn" aria-expanded={recentRuns} onClick={() => setRecentRuns(value => !value)}>{t('recent runs', 'rulări recente')}</button>
        <button type="button" className="tool-btn" aria-expanded={showDeliveries} onClick={() => setShowDeliveries(value => !value)}>{ro ? 'livrări' : 'deliveries'}</button>
        <button type="button" className="tool-btn" onClick={()=>inboxRows?setInboxRows(null):apiGet('/api/jobs/inbox?limit=50',{admin:true}).then((r:any)=>{const rows=arr(r,'items');setInboxRows(rows);if(typeof r?.unread_count==='number')setInboxUnreadCount(r.unread_count);setDiagnostic(rows.length?'':(ro?'niciun rezultat programat înregistrat':'no scheduled results recorded yet'));}).catch(err=>setDiagnostic(refusalReason(err)))}>
          {ro?'rezultate necitite':'unread results'}{unreadCount>0?` (${unreadCount})`:''}
        </button>
        {alive===false && !e && !loading && (!scheduler?.pulse || scheduler.pulse.state === 'stopped') &&
          <button className="tool-btn" onClick={()=>actA('/api/jobs/tick',{},r=>{setDiagnostic(JSON.stringify(r,null,2),true);reload();},e=>setDiagnostic(refusalReason(e)))}>{t('tick due jobs', 'pornește sarcinile scadente')} ({scheduler?.timezone || t('hub time', 'ora hub-ului')})</button>}
      </div>
      {/* A <pre> defaults to the browser's monospace: JSON takes the theme's mono, a sentence inherits the interface face. */}
      {diagnostic && <pre role={diagnosticJson ? undefined : 'status'} style={{...(diagnosticJson ? mono : { ...noteS, fontFamily: 'inherit' }),fontSize:'var(--n-fs-meta)',whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{diagnostic}</pre>}
      {showDeliveries && <DeliveryReview ro={ro} jobs={jobs} />}
      {inboxRows && inboxRows.length > 0 && (
        <div role="region" aria-label={ro ? 'Rezultate programate necitite' : 'Unread scheduled results'} style={{ padding: '4px 0', display: 'flex', flexDirection: 'column', gap: 4 }}>
          {inboxRows.map((item: any) => {
            const runId = Number(item.run_id);
            const isUnread = Boolean(item.unread);
            const markLabel = ro
              ? (isUnread ? 'Marchează citit' : 'Marchează necitit')
              : (isUnread ? 'Mark read' : 'Mark unread');
            const contLabel = ro ? 'Continuă în Chat' : 'Continue in Chat';
            return (
              <div key={String(runId)} style={{ border: '1px solid var(--panel-line)', borderRadius: 4, padding: '4px 6px' }}>
                <Row>
                  <span style={mono}>#{runId}</span>
                  <span style={noteS}>{item.job_name || item.job_id}</span>
                  <Tag c={isUnread ? 'var(--amber)' : 'var(--ink-2)'}>
                    {isUnread ? (ro ? 'necitit' : 'unread') : (ro ? 'citit' : 'read')}
                  </Tag>
                  <Tag c="var(--ink-2)">{String(item.job_kind || 'agent')}</Tag>
                  <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{showStamp(item.recorded_at)}</span>
                  <span style={{ marginLeft: 'auto', display: 'flex', gap: 5, alignItems: 'center' }}>
                    <button
                      type="button"
                      className="tool-btn"
                      aria-label={`${markLabel} #${runId}`}
                      onClick={() => actA(
                        `/api/jobs/inbox/${encodeURIComponent(String(runId))}/read`,
                        { read: isUnread },
                        (r: any) => {
                          if (typeof r?.unread_count === 'number') setInboxUnreadCount(r.unread_count);
                          if (r?.item) setInboxRows((prev) => (prev || []).map((x) => (Number(x.run_id) === runId ? r.item : x)));
                        },
                        (err: any) => setDiagnostic(refusal(refusalReason(err))),
                      )}
                    >
                      {markLabel}
                    </button>
                    {item.can_continue_in_chat ? (
                      <button
                        type="button"
                        className="tool-btn"
                        aria-label={`${contLabel} #${runId}`}
                        onClick={() => actA(
                          `/api/jobs/inbox/${encodeURIComponent(String(runId))}/continue`,
                          {},
                          (r: any) => {
                            if (typeof r?.unread_count === 'number') setInboxUnreadCount(r.unread_count);
                            if (r?.item) setInboxRows((prev) => (prev || []).map((x) => (Number(x.run_id) === runId ? r.item : x)));
                            if (r?.session_id) navigateHud('/v2/cockpit');
                          },
                          (err: any) => setDiagnostic(refusal(refusalReason(err))),
                        )}
                      >
                        {contLabel}
                      </button>
                    ) : (
                      <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
                        {ro ? 'doar script (fără Chat)' : 'script-only (no Chat)'}
                      </span>
                    )}
                  </span>
                </Row>
                <Note>{String(item.summary || item.content || '')}</Note>
                <ReplyFiles files={replyFiles(item.attachments)} lang={ro ? 'ro' : 'en'} />
              </div>
            );
          })}
        </div>
      )}
      {incidentRows && incidentRows.length > 0 && (
        <div role="region" aria-label={ro ? 'incidentele sarcinilor' : 'job incidents'} style={{ padding: '4px 0' }}>
          <Note>{ro ? 'Confirmarea închide doar incidentul. Nu repară cauza și nu reia sarcina. Verifică eroarea și starea sarcinii înainte de reluare.'
            : 'Acknowledgment closes only the incident. It does not fix the cause or resume the job. Check the error and job state before resuming.'}</Note>
          <Note>{ro ? 'Lista cuprinde până la 100 de incidente, în ordinea înregistrării, de la cel mai nou.' : 'Showing at most the newest 100 incidents.'}</Note>
          {incidentRows.map((inc: any) => (
            <Row key={String(inc.id)}>
              <span style={mono}>#{inc.id}</span>
              <span style={{ fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere', minWidth: 0 }}>
                {jobs.find(job => String(job.id) === String(inc.job_id))?.name || (ro ? 'Sarcină absentă din lista curentă' : 'Job not in current list')} ({inc.job_id}){' · '}
                {(pick(INCIDENT_STATES, ro ? 'ro' : 'en') as Record<string, string>)[inc.state] || (ro ? 'stare indisponibilă' : inc.state || 'state unavailable')}{' · '}
                {inc.state === 'closed' ? (ro ? 'confirmat' : 'acknowledged') : (ro ? 'neconfirmat' : 'not acknowledged')}{' · '}
                {inc.failure_type || (ro ? 'tip necunoscut' : 'unknown type')}{' · '}
                {ro ? 'apariții' : 'occurrences'}: {inc.occurrences ?? '?'}{' · '}
                {String(inc.safe_error || (ro ? 'diagnostic indisponibil' : 'diagnostic unavailable')).slice(0, 512)}
              </span>
              {['detected','alerted'].includes(inc.state) && (
                <button type="button" className="tool-btn" disabled={incidentBusy} style={{ marginLeft: 'auto' }} onClick={() => void acknowledgeIncident(inc)}>{ro ? `confirmă incidentul #${inc.id}` : `ack incident #${inc.id}`}</button>
              )}
            </Row>
          ))}
        </div>
      )}
      {recentRuns && <RunHistory path="/api/jobs/runs" limit={20} ro={ro} />}
      {scheduler && !scheduler.pulse && alive === false && (
        <Note c="var(--amber)">{t('scheduler not running — nothing will fire until the hub restarts its heartbeat scheduler', 'planificatorul nu rulează — nimic nu va porni până când hub-ul nu-l repornește')}</Note>
      )}
      {d && jobs.length === 0 && !e && <Note>{t('no jobs armed — pick a blueprint below, or say', 'nicio sarcină programată — alege un șablon de mai jos sau scrie')} <span style={mono}>{t('/remind every weekday at 7 | stand-up', '/remind de luni până vineri la 7 | ședința')}</span> {t('in chat', 'în chat')}</Note>}

      {jobs.map((job: any) => {
        const st = stateOf(job);
        const id = String(job.id);
        const next = job.runnable && nextRuns?.[id];
        return (
          <div key={id}>
            <Row>
              <span style={noteS}>{job.name || EM}</span> <code>{id}</code>
              <Tag c={st.color}>{statusWord(st.label, ro)}</Tag>
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{job.schedule_text || job.cron || ''}{job.one_shot ? ` · ${onceAt(job, ro)}` : ''}</span>
              {typeof next === 'string' && <time dateTime={next} style={{ fontSize: 'var(--n-fs-meta)' }}>
                {scheduler.pulse ? (ro ? 'Programată la ultima citire' : 'Next scheduled at snapshot') : t('Next scheduled', 'Următoarea')} {showStamp(next)} {Number.isNaN(Date.parse(next)) ? '' : showOffset(next)} · {scheduler.timezone}
              </time>}
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{job.action?.type || ''}</span>
              <span style={{ marginLeft: 'auto', display: 'flex', gap: 5 }}>
                <button className="tool-btn" title={t('run now', 'rulează acum')} onClick={() => drive(id, 'run')}>▶ {t('now', 'acum')}</button>
                {job.paused_reason
                  ? <button className="tool-btn" title={t('resume', 'reia')} onClick={() => drive(id, 'resume')}>⏵</button>
                  : <button className="tool-btn" title={t('pause', 'pune în pauză')} onClick={() => drive(id, 'pause')}>⏸</button>}
                <button className="tool-btn" title={t('edit name or schedule', 'modifică numele sau programul')} onClick={() => openEdit(job)}>{t('edit', 'modifică')}</button>
                <button className="tool-btn" title={t('attempts', 'rulări')} aria-expanded={!!runs[id]} onClick={() => showRuns(id)}>{t('runs', 'rulări')}</button>
                <button className="tool-btn" title={t('delete', 'șterge')} aria-label={ro ? `Șterge ${job.name}` : `Delete ${job.name}`} onClick={() => remove(id, job.name)}>✕</button>
              </span>
            </Row>
            {job.options?.workdir && <div>{t('Script workdir', 'Dosarul scriptului')}: {job.options.workdir} · {t('approval required per run', 'fiecare rulare cere aprobare')}</div>}
            {job.media_delivery && <Note c={['unknown','partial'].includes(job.media_delivery.status)?'var(--red)':undefined}>Media · {job.media_delivery.status} · {job.media_delivery.sent}/{job.media_delivery.total} {t('acknowledged', 'confirmate')} · {job.media_delivery.reason}{['unknown','partial'].includes(job.media_delivery.status) && t(' Review the Telegram channel, explicitly re-save the reminder action to authorize future sends, then resume. Do not assume an unknown item was unsent.', ' Verifică în Telegram, salvează din nou acțiunea ca să autorizezi trimiterile următoare, apoi reia. Nu presupune că un fișier cu stare necunoscută nu a fost trimis.')}</Note>}
            {editing[id] && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5, padding: '4px 0 6px' }}>
                <input aria-label={`name for ${id}`} value={editing[id]!.name}
                  onChange={(ev) => setEditing((m) => ({ ...m, [id]: { ...m[id]!, name: ev.target.value } }))}
                  placeholder={t('name', 'nume')} style={{ ...inpS, width: '100%' }} />
                <input aria-label={`when for ${id}`} value={editing[id]!.when}
                  onChange={(ev) => setEditing((m) => ({ ...m, [id]: { ...m[id]!, when: ev.target.value } }))}
                  placeholder={t('when — plain words or a five-field cron', 'când — în cuvinte sau un cron cu cinci câmpuri')} style={{ ...inpS, width: '100%' }} />
                <ScheduleBuilder ro={ro} onChange={when=>setEditing(m=>({...m,[id]:{...m[id]!,when}}))}/>
                <label>{t('Action JSON', 'Acțiunea, ca JSON')}<textarea aria-label={`action for ${id}`} value={editing[id]!.action} style={{...inpS,width:'100%'}} onChange={ev=>setEditing(m=>({...m,[id]:{...m[id]!,action:ev.target.value}}))}/></label>
                <label>{t('Notes', 'Notițe')}<textarea aria-label={`notepad for ${id}`} maxLength={4096} style={{...inpS,width:'100%'}} value={notes[id] || ''} onChange={e=>setNotes(m=>({...m,[id]:e.target.value}))}/></label>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button className="tool-btn" onClick={()=>apiPut(`/api/jobs/${encodeURIComponent(id)}/notepad`,{text:notes[id] || ''},{admin:true}).then(()=>{setRunNote(m=>({...m,[id]:t('notes saved', 'notițe salvate')}));reload();}).catch(e=>setRunNote(m=>({...m,[id]:refusalReason(e)})))}>{t('save notes', 'salvează notițele')}</button>
                  <button className="tool-btn" onClick={()=>kvEntries[id]?setKvEntries(m=>({...m,[id]:null})):apiGet(`/api/jobs/${encodeURIComponent(id)}/notepad/keys`,{admin:true}).then((r:any)=>setKvEntries(m=>({...m,[id]:arr(r,'entries')}))).catch(e=>setRunNote(m=>({...m,[id]:refusal(refusalReason(e))})))}>{t('notepad keys', 'cheile notițelor')}</button>
                </div>
                {kvEntries[id] !== undefined && kvEntries[id] !== null && (
                  <div role="group" aria-label={`notepad keys for ${id}`} style={{ display: 'flex', flexDirection: 'column', gap: 4, padding: '4px 6px', border: '1px solid var(--panel-line)', borderRadius: 4 }}>
                    {kvEntries[id]!.map((kv) => (
                      <Row key={kv.key}>
                        <span style={mono}>{kv.key}</span>
                        <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{kv.value}</span>
                        <button className="tool-btn" style={{ marginLeft: 'auto' }} onClick={() => apiDelete(`/api/jobs/${encodeURIComponent(id)}/notepad/keys?key=${encodeURIComponent(kv.key)}`, { admin: true }).then(() => { setKvEntries((m) => ({ ...m, [id]: (m[id] || []).filter((x) => x.key !== kv.key) })); setRunNote((m) => ({ ...m, [id]: `${t('deleted key', 'cheie ștearsă:')} ${kv.key}` })); }).catch((err) => setRunNote((m) => ({ ...m, [id]: refusal(refusalReason(err)) })))}>{t('delete key', 'șterge cheia')} {kv.key}</button>
                      </Row>
                    ))}
                    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                      <input aria-label={`notepad key name for ${id}`} placeholder={t('key', 'cheie')} value={kvDraft[id]?.key || ''} onChange={(ev) => setKvDraft((m) => ({ ...m, [id]: { key: ev.target.value, value: m[id]?.value || '' } }))} style={{ ...inpS, width: 120 }} />
                      <input aria-label={`notepad key value for ${id}`} placeholder={t('value', 'valoare')} value={kvDraft[id]?.value || ''} onChange={(ev) => setKvDraft((m) => ({ ...m, [id]: { key: m[id]?.key || '', value: ev.target.value } }))} style={{ ...inpS, flex: 1, minWidth: 140 }} />
                      <button className="tool-btn" onClick={() => { const k = (kvDraft[id]?.key || '').trim(); const v = kvDraft[id]?.value || ''; if (!k) return; apiPut(`/api/jobs/${encodeURIComponent(id)}/notepad/keys`, { key: k, value: v }, { admin: true }).then(() => { setKvEntries((m) => ({ ...m, [id]: [...(m[id] || []).filter((x) => x.key !== k), { key: k, value: v }] })); setKvDraft((m) => ({ ...m, [id]: { key: '', value: '' } })); setRunNote((m) => ({ ...m, [id]: `${t('saved key', 'cheie salvată:')} ${k}` })); }).catch((err) => setRunNote((m) => ({ ...m, [id]: refusal(refusalReason(err)) }))); }}>{t('set key', 'salvează cheia')}</button>
                    </div>
                  </div>
                )}
                <OptionsEditor toolsets={arr(toolCatalog.d, 'toolsets')} targets={places} home={defaultTarget(editing[id]!.action)} ro={ro} value={editing[id]!.options} onChange={options=>setEditing(m=>({...m,[id]:{...m[id]!,options}}))}/>
                <div style={{ display: 'flex', gap: 6 }}>
                  <button className="tool-btn" onClick={() => saveEdit(id)}>{t('save', 'salvează')}</button>
                  <button className="tool-btn" onClick={() => setEditing((m) => ({ ...m, [id]: null }))}>{t('cancel', 'renunță')}</button>
                  <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', alignSelf: 'center' }}>
                    {t('editing a paused job leaves it paused', 'o sarcină în pauză rămâne în pauză după modificare')}
                  </span>
                </div>
              </div>
            )}
            {job.paused_reason && <Note c="var(--amber)">{t('paused', 'în pauză')} · {String(job.paused_reason)}</Note>}
            {job.last_status && (
              <Note>
                {t('last', 'ultima rulare:')} <span style={{ color: STATUS_COLOR[job.last_status] || 'var(--ink-2)' }}>{statusWord(job.last_status, ro)}</span>
                {job.last_run_at ? ` · ${showStamp(job.last_run_at)}` : ''}{job.last_summary ? ` · ${summaryWords(String(job.last_summary), ro).slice(0, 140)}` : ''}
              </Note>
            )}
            {runNote[id] && <Note c={isRefusal(runNote[id]) ? 'var(--red)' : 'var(--accent-light)'}>{runNote[id]}</Note>}
            {runs[id] && <RunHistory path={`${JOBS_PATH}/${encodeURIComponent(id)}/runs`} limit={5} jobId={id} ro={ro} />}
          </div>
        );
      })}

      <div style={{ marginTop: 10, borderTop: '1px solid var(--panel-line)', paddingTop: 8 }}>
        <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginBottom: 4 }}>{t('ARM A JOB', 'PROGRAMEAZĂ O SARCINĂ')}</div>
        <select aria-label="blueprint" value={blueprint} onChange={(ev) => choose(ev.target.value)} style={{ ...inpS, width: '100%' }}>
          <option value="">{t('blueprint…', 'șablon…')}</option>
          {blueprints.map((b) => <option key={b.id} value={b.id}>{blueprintTitle(b, ro)} — {blueprintAbout(b, ro)}</option>)}
        </select>
        <div role="group" aria-label="Automation blueprint gallery" style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(140px,1fr))',gap:6,marginTop:8}}>
          {blueprints.map((b)=><button key={b.id} className="tool-btn" title={blueprintAbout(b, ro)} aria-pressed={blueprint===b.id} onClick={()=>choose(b.id)}>{blueprintTitle(b, ro)}</button>)}
        </div>
        {chosen && (
          <div ref={formRef} style={{ display: 'flex', flexDirection: 'column', gap: 5, marginTop: 5 }}>
            {filledFrom && <Note c="var(--amber)"><span role="status">{filledFrom === 'link'
              ? (ro ? 'Completat dintr-un link. Verifică fiecare câmp: nimic nu e programat până nu apeși „programează”.' : 'Filled in from a link. Check every field: nothing is scheduled until you press arm.')
              : (ro ? 'Completat din sugestie. Nimic nu e programat până nu apeși „programează”.' : 'Filled in from the suggestion. Nothing is scheduled until you press arm.')}</span></Note>}
            <BlueprintForm blueprint={chosen} values={typed} onChange={setTyped} ro={ro} />
            <ScheduleBuilder ro={ro} onChange={when => setTyped(({time: _time, days: _days, ...rest}) => ({...rest, schedule_text: when}))}/>
            <OptionsEditor toolsets={arr(toolCatalog.d, 'toolsets')} targets={places} ro={ro} value={options} onChange={setOptions}/>
            {chosen.slash && chosen.link && <details>
              <summary>{ro ? 'Din chat sau dintr-un link' : 'From chat or from a link'}</summary>
              <code style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>{chosen.slash}</code>
              <div><a href={appUrl(chosen.link)}>{ro ? `Link către formularul ${blueprintTitle(chosen, ro)}` : `Link to the ${chosen.title} form`}</a></div>
            </details>}
            <div style={{ display: 'flex', gap: 6 }}>
              <button className="tool-btn" disabled={creating} onClick={arm}>{t('arm', 'programează')}</button>
              <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', alignSelf: 'center' }}>{t('a task-type job still crosses the approval queue; a reminder never touches the model', 'o sarcină de tip task trece tot prin coada de aprobări; un memento nu folosește niciodată modelul')}</span>
            </div>
          </div>
        )}
        <button className="tool-btn" disabled={creating} onClick={()=>{setNote(null);setCreationRecovery(null);setCustom(true);}}>{t('custom job', 'sarcină proprie')}</button>
        {custom && <JobCreateDialog toolsets={arr(toolCatalog.d, 'toolsets')} targets={places} ro={ro} onClose={()=>{guard.cancel();setCreationRecovery(null);setCustom(false);}} error={note} guard={guard.view} onSave={createCustom} busy={creating} recovery={recovery}/>}
        {!custom && guard.view}
        {note && !custom && <Note c={isRefusal(note) ? 'var(--red)' : 'var(--accent-light)'}>{note}</Note>}
        {!custom && recovery}
      </div>
    </Card>
  );
}


/** A full-width home for jobs, usable even before other Autonomy telemetry is connected. */
export function JobsWorkspace() {
  // H132 — the page's toolbar sits in the shell's page header (cleared when the mode changes).
  const [generation, setGeneration] = useState(0);
  const t = inTwo(useRomanian());
  usePageHeader(<button className="tool-btn" onClick={() => setGeneration((n) => n + 1)}>{t('refresh automations', 'actualizează')}</button>, [t('en', 'ro')]);
  return <section aria-label="Scheduled automations" style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 24px' }}>
    <header style={{ marginBottom: 20 }}>
      <h1 style={{ margin: '0 0 8px' }}>{t('Scheduled automations', 'Automatizări programate')}</h1>
      <p style={{ margin: 0, color: 'var(--ink-2)' }}>{t('Manage recurring work, review runs, or start from one of sixteen blueprints.', 'Gestionează ce se repetă, verifică rulările sau pornește de la unul dintre cele șaisprezece șabloane.')}</p>
    </header>
    <JobsPanel key={generation} />
  </section>;
}
