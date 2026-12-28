/* Execution targets (H219, H280) — where terminal commands run, and what they may use there.

   The owner chooses one target; a command that names none goes there, whether the model, a quick command or
   /verify asks for it. The hub's own switches in .env stay above this page: a target they hold off says
   which one is missing. Nothing runs from here: "try it" makes a request that waits in Approvals.
   Each target offers the limits it can hold a command to. A container can stay between commands; its
   session can be ended here, with its files or without.

   GET /api/environments/targets · PUT /api/environments/chosen · PUT /api/environments/targets/{name} ·
   POST /api/environments/targets/{name}/session/end · POST /api/environments/try */
import React, { useState } from 'react';
import { apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { Card, State, Tag, inpS, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { defineStrings, pick } from '../frame/strings';
import { useRomanian } from './memory-removal';

export const TARGETS_PATH = '/api/environments/targets';

export type Target = {
  name: string; backend: 'local' | 'docker' | 'ssh'; usable: boolean; enabled: boolean; chosen: boolean;
  why: { code: string; needs: string[]; said: string } | null; last_used: string | null;
  limits: Limits; can_limit: string[]; cannot: string;
  session: { state: 'running' | 'ended'; ends_at: number; containers: number; bytes: number | null } | null;
};
type Limits = Partial<Record<LimitName, number>> & { session?: boolean };
type LimitName = 'timeout_s' | 'lifetime_minutes' | 'cpus' | 'memory_mb' | 'processes' | 'storage_mb';
type Listing = { targets: Target[]; chosen: string; saved: boolean; missing: string | null; ranges: Record<LimitName, [number, number]>; session_minutes: number };

const META: React.CSSProperties = { ...noteS, color: 'var(--ink-2)' };
const PLACES = defineStrings({
  en: { local: 'this computer', docker: 'a container on this computer, without network', ssh: 'another machine, over SSH' },
  ro: { local: 'acest calculator', docker: 'un container pe acest calculator, fără rețea', ssh: 'alt calculator, prin SSH' },
});

const LIMITS = defineStrings({
  en: { timeout_s: 'longest command, in seconds', cpus: 'processors', memory_mb: 'memory, in MB', processes: 'programs at once',
    storage_mb: 'files, in MB', lifetime_minutes: 'lifetime, in minutes' },
  ro: { timeout_s: 'cea mai lungă comandă, în secunde', cpus: 'procesoare', memory_mb: 'memorie, în MB', processes: 'programe deodată',
    storage_mb: 'fișiere, în MB', lifetime_minutes: 'durată de viață, în minute' },
});
const WHY = defineStrings({
  en: { reserved: 'This name is reserved. No command can run there.',
    docker: 'Docker does not answer on this computer. A command for a container never runs outside one.', switched_off: 'You switched it off.' },
  ro: { reserved: 'Numele este rezervat. Nicio comandă nu poate rula acolo.',
    docker: 'Docker nu răspunde pe acest calculator. O comandă pentru container nu rulează niciodată în afara lui.', switched_off: 'L-ai oprit tu.' },
});

/** What keeps commands from a target, in the language of the page. */
export function whyWords(target: Target, ro: boolean): string {
  const why = target.why;
  if (!why) return '';
  if (!ro) return why.said;
  const needs = why.needs.join(', ');
  if (why.code === 'flags') return `Pune ${needs} pe 1 în .env-ul hub-ului și pornește hub-ul din nou.`;
  if (why.code === 'undeclared') return `Niciun calculator folosibil cu acest nume nu este în ${needs}.`;
  return (pick(WHY, 'ro') as Record<string, string>)[why.code] ?? why.said;
}

/** The limits that are set, in a line. */
export function limitWords(target: Target, ro: boolean): string {
  const words = pick(LIMITS, ro ? 'ro' : 'en');
  const set = (Object.keys(words) as LimitName[]).filter((key) => target.limits[key] != null).map((key) => `${words[key]}: ${target.limits[key]}`);
  if (target.limits.session) set.unshift(ro ? 'păstrează o sesiune' : 'keeps a session');
  return `${ro ? 'Limite' : 'Limits'}: ${set.join(' · ')}`;
}

const refused = (error: any): string => (typeof error?.body?.detail === 'string' && error.body.detail) || refusalReason(error);

/** The limits of one target. An empty field is no limit of the owner's. */
function LimitsForm({ target, ranges, sessionMinutes, busy, ro, save }: { target: Target; ranges: Listing['ranges']; sessionMinutes: number;
  busy: boolean; ro: boolean; save: (limits: Limits) => void }) {
  const [text, setText] = useState<Record<string, string>>(() => Object.fromEntries(
    Object.entries(target.limits).filter(([key]) => key !== 'session').map(([key, value]) => [key, String(value)])));
  const [session, setSession] = useState(target.limits.session === true);
  const offered = (Object.keys(ranges) as LimitName[]).filter((key) => target.can_limit.includes(key)
    && (target.backend !== 'docker' || session || (key !== 'storage_mb' && key !== 'lifetime_minutes')));
  const words = pick(LIMITS, ro ? 'ro' : 'en');
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const limits: Limits = target.can_limit.includes('session') ? { session } : {};
    for (const key of offered) if ((text[key] ?? '').trim()) limits[key] = Number(text[key]);
    save(limits);
  };
  return <form onSubmit={submit} aria-label={`${ro ? 'limitele pentru' : 'limits of'} ${target.name}`} style={{ padding: '6px 0' }}>
    {target.can_limit.includes('session') && <label style={{ ...META, display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4 }}>
      <input type="checkbox" checked={session} onChange={(event) => setSession(event.target.checked)} />
      {ro ? 'Păstrează o sesiune: comenzile intră într-un container care rămâne, cu un folder al lui'
        : 'Keep a session: commands go into one container that stays, with a folder of its own'}</label>}
    <div style={{ display: 'grid', gap: 6, gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))' }}>
      {offered.map((key) => <label key={key} style={{ ...META, display: 'block' }}>{words[key]}
        <input type="number" min={ranges[key][0]} max={ranges[key][1]} step={1} value={text[key] ?? ''} style={{ ...inpS, width: '100%' }}
          placeholder={key === 'lifetime_minutes' && target.backend === 'docker' ? String(sessionMinutes) : ro ? 'nelimitat de tine' : 'not set'}
          onChange={(event) => setText((had) => ({ ...had, [key]: event.target.value }))} /></label>)}
    </div>
    <div style={{ ...META, marginTop: 4 }}>{target.backend === 'local'
      ? (ro ? 'O comandă care trece de o limită este oprită cu tot ce a pornit. Limitele opresc un program scăpat de sub control, nu unul care le ocolește: pentru acela folosește containerul.'
        : 'A command that passes a limit is ended with all it started. The limits stop a program that runs away, not one that works around them: use the container for that.')
      : target.backend === 'ssh' ? (ro ? 'Hub-ul poate limita acolo doar timpul.' : 'The hub can hold only the time there.')
        : session ? (ro ? 'Dacă un container se încheie, comanda următoare continuă în altul, cu aceleași fișiere.' : 'If a container ends, the next command goes on in another one with the same files.')
          : (ro ? 'Fiecare comandă primește un container nou, care nu păstrează fișiere.' : 'Each command gets a new container, which keeps no files.')}</div>
    <button type="submit" className="tool-btn" disabled={busy} style={{ marginTop: 4 }}>{ro ? 'salvează limitele' : 'save the limits'}</button>
  </form>;
}

export function ExecutionTargetsPanel() {
  const ro = useRomanian();
  const { d, e, loading, reload } = useApi(TARGETS_PATH, true, true);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const listing = d as Listing | null;
  const targets = Array.isArray(listing?.targets) ? listing!.targets : [];
  const chosen = targets.find((t) => t.chosen);

  const make = async (change: () => Promise<unknown>, done: (reply: any) => string) => {
    setBusy(true); setSaid(null);
    try { setSaid({ bad: false, text: done(await change()) }); } catch (error) { setSaid({ bad: true, text: refused(error) }); }
    setBusy(false);
    reload();
  };
  const use = (t: Target) => make(() => apiPut('/api/environments/chosen', { target: t.name }, { admin: true }),
    () => (ro ? `De acum comenzile rulează pe ${t.name}. O cerere care așteaptă deja rămâne pe ținta scrisă pe ea.`
      : `Commands run on ${t.name} from now on. A request that waits already keeps the target written on it.`));
  const flip = (t: Target) => make(() => apiPut(`/api/environments/targets/${t.name}`, { enabled: !t.enabled }, { admin: true }),
    () => (t.enabled ? (ro ? `${t.name} este oprit.` : `${t.name} is off.`) : (ro ? `${t.name} este pornit.` : `${t.name} is on.`)));
  const hold = (t: Target, limits: Limits) => make(() => apiPut(`/api/environments/targets/${t.name}`, { limits }, { admin: true }),
    () => { setOpen(null); return ro ? `Limitele pentru ${t.name} sunt salvate. Valabile de la comanda următoare.` : `The limits of ${t.name} are saved. They hold from the next command on.`; });
  const end = (t: Target, files: boolean) => {
    if (files && !window.confirm(ro ? `Ștergi fișierele păstrate de sesiunea ${t.name}? Nu se pot recupera.` : `Remove the files that the session of ${t.name} kept? They do not come back.`)) return;
    void make(() => apiPost(`/api/environments/targets/${t.name}/session/end`, { files }, { admin: true }),
      () => (files ? (ro ? 'Sesiunea s-a încheiat și fișierele ei sunt șterse.' : 'The session is over and its files are removed.')
        : (ro ? 'Containerul s-a oprit. Fișierele lui au rămas.' : 'The container is ended. Its files are still there.')));
  };
  const tryIt = () => make(() => apiPost('/api/environments/try', {}, { admin: true }),
    (reply) => (ro ? `Cererea ${reply.task_id} așteaptă în Aprobări. După ce o aprobi, răspunsul ei spune unde a rulat.`
      : `Request ${reply.task_id} waits in Approvals. Once you approve it, its answer says where it ran.`));

  return <Card title={ro ? 'UNDE RULEAZĂ COMENZILE' : 'EXECUTION TARGETS'} live={d ? 'live' : undefined} onReload={reload}
    sub={ro ? 'ținta comenzilor de terminal care nu numesc una' : 'where a terminal command runs that names no target'}>
    <State e={e} loading={loading} n={d ? 1 : 0} />
    {said && <div role={said.bad ? 'alert' : 'status'} style={{ ...META, color: said.bad ? 'var(--red)' : 'var(--ink-2)' }}>{said.text}</div>}
    {listing?.missing && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>{ro
      ? `Ținta aleasă, ${listing.missing}, nu mai există. Comenzile sunt refuzate până alegi alta.`
      : `The target you chose, ${listing.missing}, is gone. Commands are refused until you choose another.`}</div>}
    {chosen && !chosen.usable && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>{ro
      ? `Comenzile ar merge pe ${chosen.name}, care nu poate rula nimic acum, așa că sunt refuzate.`
      : `Commands would go to ${chosen.name}, which can run nothing now, so they are refused.`}</div>}
    {targets.map((t) => <section key={t.name} aria-label={t.name} data-testid={`target-${t.name}`} style={{ borderTop: '1px solid var(--panel-line)', padding: '6px 0' }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={mono}>{t.name}</span>
        <Tag c={t.usable ? 'var(--green)' : 'var(--ink-2)'}>{t.usable ? (ro ? 'gata' : 'ready') : (ro ? 'nu poate rula' : 'cannot run')}</Tag>
        {t.chosen && <Tag c="var(--cyan)">{ro ? 'comenzile rulează aici' : 'commands run here'}</Tag>}
        {t.why?.code !== 'reserved' && <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
          {t.chosen && t.usable && <button type="button" className="tool-btn" disabled={busy} onClick={tryIt}>{ro ? 'încearcă…' : 'try it…'}</button>}
          {!t.chosen && <button type="button" className="tool-btn" disabled={busy || !t.usable} aria-label={`${ro ? 'folosește' : 'use'} ${t.name}`}
            onClick={() => use(t)}>{ro ? 'folosește' : 'use this target'}</button>}
          <button type="button" className="tool-btn" aria-expanded={open === t.name} aria-label={`${ro ? 'limitele pentru' : 'set the limits of'} ${t.name}`}
            onClick={() => setOpen(open === t.name ? null : t.name)}>{ro ? 'limite…' : 'limits…'}</button>
          <button type="button" className="tool-btn" disabled={busy} aria-label={`${t.enabled ? (ro ? 'oprește' : 'switch off') : (ro ? 'pornește' : 'switch on')} ${t.name}`}
            onClick={() => flip(t)}>{t.enabled ? (ro ? 'oprește' : 'switch off') : (ro ? 'pornește' : 'switch on')}</button>
        </span>}
      </div>
      <div style={META}>{pick(PLACES, ro ? 'ro' : 'en')[t.backend] ?? t.backend}
        {t.last_used && ` · ${ro ? 'ultima comandă' : 'last command'} ${showDateTime(t.last_used)}`}</div>
      {Object.keys(t.limits).length > 0 && <div style={META}>{limitWords(t, ro)}</div>}
      {t.cannot && <div role="alert" style={{ ...META, color: 'var(--amber)' }}>{t.cannot} {ro ? 'Comenzile de aici sunt refuzate până schimbi limita.' : 'Commands here are refused until you change it.'}</div>}
      {t.session && <div style={{ ...META, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <span>{t.session.state === 'running'
          ? (ro ? `Containerul rulează; sesiunea se încheie la ${showDateTime(t.session.ends_at * 1000)}` : `Its container runs; the session ends at ${showDateTime(t.session.ends_at * 1000)}`)
          : (ro ? 'Niciun container nu rulează acum' : 'No container runs now')}
          {t.session.bytes !== null && ` · ${(t.session.bytes / 1_048_576).toFixed(1)} MB ${ro ? 'de fișiere' : 'of files'}`}</span>
        {t.session.state === 'running' && <button type="button" className="tool-btn" disabled={busy} onClick={() => end(t, false)}>{ro ? 'oprește containerul' : 'end the container'}</button>}
        <button type="button" className="tool-btn" disabled={busy} onClick={() => end(t, true)}>{ro ? 'șterge fișierele…' : 'remove the files…'}</button>
      </div>}
      {open === t.name && listing && <LimitsForm target={t} ranges={listing.ranges} sessionMinutes={listing.session_minutes} busy={busy} ro={ro} save={(limits) => hold(t, limits)} />}
      {t.why && <div style={{ ...META, overflowWrap: 'anywhere' }}>{whyWords(t, ro)}</div>}
    </section>)}
    {d && <div style={{ ...META, borderTop: '1px solid var(--panel-line)', paddingTop: 6 }}>{ro
      ? 'Terminalul din aplicație, scripturile programate, verificările unui obiectiv și sub-agenții lucrează cu fișiere de pe acest calculator, așa că cererile lor îl numesc pe el.'
      : 'The terminal of the app, scheduled scripts, the checks of a goal and sub-agents work with files of this computer, so their requests name it.'}</div>}
  </Card>;
}
