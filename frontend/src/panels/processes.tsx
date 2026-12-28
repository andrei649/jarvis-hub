/* Background programs (H302, H023, H588) — what an approved command left running on the hub's computer, or on a
   machine declared for SSH. One there goes on while the hub is off; while its machine does not answer, nothing is
   known of it, and that is what this page says.

   A program gets here only through an approved `terminal_run` with a time limit. This page reads what it
   prints, ends it with everything it started, and asks for the same command again: that request waits in
   Approvals like the first one, so nothing starts from here.

   GET /api/processes · GET /api/processes/{id}/output?after= · POST …/{id}/stop · POST …/{id}/restart */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { showDateTime } from '../clock';
import { Card, State, Tag, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { useRomanian } from './memory-removal';
import { defineStrings, fmt, pick } from '../frame/strings';

export const PROCESSES_PATH = '/api/processes';
const LIST_EVERY_MS = 5_000;
const READ_EVERY_MS = 2_000;
/* What one program shows here at most; older lines go, as on the hub. */
const SHOWN_CHARS = 60_000;

export type Program = {
  id: string; status: 'running' | 'exited' | 'stopped' | 'lost'; why: string; command: string; cwd: string; agent: string;
  exit_code: number | null; started_at: number; ends_at: number; ended_at: number | null; minutes: number;
  ready_port: number | null; ready_at: number | null; pid?: number;
  target?: string; elsewhere?: boolean; left?: number;
  unreachable?: { since: number; code: string; why: string; stopping: string } | null; said?: string;
};
type Output = { text: string; next: number; missed: number };

const WHY: Record<string, [string, string]> = {
  owner: ['you stopped it', 'l-ai oprit tu'], agent: ['the agent stopped it', 'l-a oprit agentul'],
  run: ['the work it belonged to ended', 's-a încheiat lucrarea din care făcea parte'],
  time_limit: ['its time limit was reached', 'a ajuns la limita de timp'], estop: ['the emergency stop ended it', 'l-a oprit oprirea de urgență'],
  hub_stop: ['the hub stopped', 's-a oprit hub-ul'], hub_lost: ['the hub had ended without stopping it', 'hub-ul se închisese fără să-l oprească'],
  memory_limit: ['it used more memory than its target allows', 'a folosit mai multă memorie decât permite ținta lui'],
  processes_limit: ['it had more processes than its target allows', 'a avut mai multe procese decât permite ținta lui'],
  storage_limit: ['it wrote more to the disk than its target allows', 'a scris pe disc mai mult decât permite ținta lui'],
  limit_unwatched: ['what it used could not be measured any more', 'nu s-a mai putut măsura ce folosește'],
  output_limit: ['it printed more than its request allows', 'a scris mai mult decât permite cererea lui'],
};

/* How a program on another machine was lost. */
const LOST_THERE = defineStrings({
  en: {
    never_began: 'It did not begin: the connection to {machine} was lost while it was being started.',
    watch_gone: 'It is gone from {machine}, and how it ended is not known. {machine} was started again, or something there ended what watched over it.',
    not_heard: 'Its time limit is over and {machine} has not answered for a day, so how it ended is not known.',
  },
  ro: {
    never_began: 'Nu a pornit: legătura cu {machine} s-a pierdut cât era pornit.',
    watch_gone: 'Nu mai este pe {machine} și nu se știe cum s-a încheiat. {machine} a fost repornit sau ceva de acolo a oprit ce îl supraveghea.',
    not_heard: 'Limita lui de timp a trecut și {machine} nu a mai răspuns de o zi, așa că nu se știe cum s-a încheiat.',
  },
});

/* Why a machine is not known to answer. One without a line here comes in the hub's words. */
const NOT_ANSWERING = defineStrings({
  en: {
    ssh_error: 'the machine does not answer',
    host_key_refused: 'it shows another host key than the pinned one, so it may be another machine',
    key_refused: 'it does not take the key of this hub',
    timeout: 'the machine did not answer in time',
    ssh_target_not_declared: 'this hub no longer declares the machine',
    other_machine: 'its name is declared for another address or account now',
    switched_off: 'commands on other machines are switched off on this hub',
    answer_invalid: 'its answer could not be read',
  },
  ro: {
    ssh_error: 'mașina nu răspunde',
    host_key_refused: 'arată altă cheie decât cea fixată, deci poate fi altă mașină',
    key_refused: 'nu acceptă cheia acestui hub',
    timeout: 'mașina nu a răspuns la timp',
    ssh_target_not_declared: 'hub-ul nu mai are mașina declarată',
    other_machine: 'numele ei este declarat acum pentru altă adresă sau alt cont',
    switched_off: 'comenzile pe alte mașini sunt oprite pe acest hub',
    answer_invalid: 'răspunsul ei nu a putut fi citit',
  },
});

const PROGRAM_STATES = defineStrings({
  en: { running: 'running', exited: 'exited', stopped: 'stopped', lost: 'lost', unknown: 'not known' },
  ro: { running: 'rulează', exited: 'încheiat', stopped: 'oprit', lost: 'necunoscut', unknown: 'nu se știe' },
});

function span(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 90) return `${s} s`;
  const minutes = Math.round(s / 60);
  return minutes < 120 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** How it is with one program, in a sentence. */
export function programWords(p: Program, now: number, ro: boolean): string {
  const there = p.elsewhere ? (ro ? ` pe ${p.target}` : ` on ${p.target}`) : '';
  const left = !p.left ? '' : ro ? ` ${p.left} dintre procesele lui nu au putut fi oprite și încă rulează${there}.`
    : ` ${p.left} of its processes could not be ended and still run${there}.`;
  if (p.status === 'running' && p.unreachable) {
    const since = showDateTime(p.unreachable.since * 1000), ends = showDateTime(p.ends_at * 1000);
    const stopping = p.unreachable.stopping ? (ro ? `Se oprește de îndată ce ${p.target} răspunde.` : `It is ended as soon as ${p.target} answers.`)
      : ro ? 'Hub-ul întreabă mai departe.' : 'The hub goes on asking.';
    const why = (pick(NOT_ANSWERING, ro ? 'ro' : 'en') as Record<string, string>)[p.unreachable.code] ?? p.unreachable.why;
    return ro ? `Nu se știe nimic din ${since}: ${why}. Dacă încă rulează${there}, se oprește acolo cel târziu la ${ends}. ${stopping}`
      : `Not known since ${since}: ${why}. If it still runs${there}, it ends there at ${ends} at the latest. ${stopping}`;
  }
  if (p.status === 'running') {
    const ready = p.ready_port ? p.ready_at
      ? (ro ? `, răspunde pe portul ${p.ready_port}` : `, answers on port ${p.ready_port}`)
      : (ro ? `, încă nu răspunde pe portul ${p.ready_port}` : `, does not answer on port ${p.ready_port} yet`) : '';
    const ends = showDateTime(p.ends_at * 1000);
    return ro ? `Rulează${there} de ${span(now - p.started_at)}${ready}; se oprește cel târziu la ${ends}.`
      : `Running${there} for ${span(now - p.started_at)}${ready}; ends at ${ends} at the latest.`;
  }
  const lost = pick(LOST_THERE, ro ? 'ro' : 'en') as Record<string, string>;
  if (p.status === 'lost' && lost[p.why]) return fmt(lost[p.why], { machine: p.target ?? '' }) + left;
  if (p.status === 'lost') {
    const ended = ro ? 'S-a încheiat cât hub-ul nu rula, așa că nu i se știe codul de ieșire.'
      : 'It ended while the hub was not running, so its exit code is not known.';
    if (p.why === 'hub_lost_rest_ended') return `${ended} ${ro ? 'Ce pornise el încă rula și a fost oprit când a revenit hub-ul.'
      : 'What it had started still ran and was ended when the hub came back.'}`;
    if (p.why === 'hub_lost_rest_left') return `${ended} ${ro ? `În sesiunea lui, ${p.pid}, încă rulează programe. Hub-ul nu poate ști dacă el le-a pornit, așa că le-a lăsat în pace.`
      : `Programs in its session ${p.pid} still run. The hub cannot tell whether it started them, so it left them alone.`}`;
    return ended;
  }
  const after = span((p.ended_at ?? now) - p.started_at);
  const why = WHY[p.why];
  if (p.status === 'stopped') return ro ? `S-a încheiat după ${after}: ${why ? why[1] : p.why}.${left}` : `Ended after ${after}: ${why ? why[0] : p.why}.${left}`;
  if (p.exit_code != null && p.exit_code < 0) return ro ? `S-a încheiat după ${after}, cu semnalul ${-p.exit_code}.` : `Ended after ${after} by signal ${-p.exit_code}.`;
  return ro ? `S-a încheiat după ${after}, cu codul de ieșire ${p.exit_code ?? '?'}.${left}` : `Ended after ${after} with exit code ${p.exit_code ?? '?'}.${left}`;
}

const colour = (p: Program) => (p.unreachable ? 'var(--amber)' : p.status === 'running' ? 'var(--green)' : p.status === 'exited' && p.exit_code === 0 ? 'var(--ink-2)' : 'var(--amber)');

function ProgramOutput({ program, ro }: { program: Program; ro: boolean }) {
  const [text, setText] = useState<string | null>(null);
  const [cut, setCut] = useState(false);
  const [refusal, setRefusal] = useState('');
  const next = useRef<number | null>(null);
  const read = useCallback(async () => {
    try {
      const after = next.current === null ? '' : `?after=${next.current}`;
      const reply = await apiGet(`/api/processes/${program.id}/output${after}`, { admin: true }) as { output: Output };
      const first = next.current === null;
      next.current = reply.output.next;
      setRefusal('');
      if (reply.output.missed > 0) setCut(true);
      setText((had) => `${first || had === null ? '' : had}${reply.output.text}`.slice(-SHOWN_CHARS));
    } catch (error) { setRefusal(refusalReason(error)); }
  }, [program.id]);
  useEffect(() => { void read(); }, [read, program.status]);
  useEffect(() => {
    if (program.status !== 'running') return undefined;
    const timer = setInterval(() => { void read(); }, READ_EVERY_MS);
    return () => clearInterval(timer);
  }, [read, program.status]);
  if (refusal) return <div role="alert" style={{ ...noteS, color: 'var(--red)' }}>{refusal}</div>;
  return <>
    {cut && <div style={{ ...noteS, color: 'var(--ink-2)' }}>{ro ? 'Se păstrează doar partea cea mai nouă.' : 'Only the newest part is kept.'}</div>}
    <pre aria-label={ro ? `ce a scris ${program.id}` : `output of ${program.id}`} tabIndex={0} style={{ ...mono, whiteSpace: 'pre-wrap', wordBreak: 'break-word',
      maxHeight: 320, overflow: 'auto', margin: '4px 0', color: 'var(--ink)' }}>{text === null ? '…' : text || (ro ? '(nu a scris nimic încă)' : '(it printed nothing yet)')}</pre>
  </>;
}

export function ProcessesPanel() {
  const ro = useRomanian();
  const { d, e, loading, reload } = useApi(PROCESSES_PATH, true, true);
  const programs: Program[] = Array.isArray((d as any)?.processes) ? (d as any).processes : [];
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<{ bad: boolean; text: string } | null>(null);
  const running = programs.some((p) => p.status === 'running');
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(reload, LIST_EVERY_MS);
    return () => clearInterval(timer);
  }, [running, reload]);

  const ask = async (p: Program, verb: 'stop' | 'restart') => {
    setBusy(p.id);
    setSaid(null);
    try {
      const path = verb === 'stop' ? `/api/processes/${p.id}/stop` : `/api/processes/${p.id}/restart`;
      const reply = await apiPost(path, {}, { admin: true }) as { task_id?: number } & Partial<Program>;
      const goesOn = verb === 'stop' && reply.status === 'running';          // its machine does not answer, or it does not end
      setSaid({ bad: goesOn, text: goesOn ? `${p.id}: ${programWords({ ...p, ...reply }, Date.now() / 1000, ro)}` : verb === 'stop' ? (ro ? `${p.id} s-a oprit, cu tot ce pornise.` : `${p.id} is stopped, with everything it started.`)
        : (ro ? `Cererea ${reply.task_id} așteaptă în Aprobări ca să-l pornească din nou.` : `Request ${reply.task_id} waits in Approvals to start it again.`) });
    } catch (error) { setSaid({ bad: true, text: refusalReason(error) }); }
    setBusy(null);
    reload();
  };

  const now = Date.now() / 1000;
  return <Card title={ro ? 'PROGRAME ÎN FUNDAL' : 'BACKGROUND PROGRAMS'} live={d ? 'live' : undefined} onReload={reload}
    sub={ro ? 'pornite de comenzi aprobate, fiecare cu o limită de timp; unul de pe altă mașină merge mai departe și cu hub-ul oprit' : 'started by approved commands, each with a time limit; one on another machine goes on while the hub is off'}>
    <State e={e} loading={loading} n={d ? 1 : 0} />
    {said && <div role={said.bad ? 'alert' : 'status'} style={{ ...noteS, color: said.bad ? 'var(--red)' : 'var(--ink-2)' }}>{said.text}</div>}
    {d && programs.length === 0 && <div style={{ ...noteS, color: 'var(--ink-2)' }}>{ro
      ? 'Niciun program. Un agent pornește unul când cere o comandă care merge mai departe (o compilare, un server), iar tu o aprobi.'
      : 'No program. An agent starts one when it asks for a command that goes on (a build, a server) and you approve it.'}</div>}
    {programs.map((p) => <div key={p.id} data-testid={`program-${p.id}`} style={{ borderTop: '1px solid var(--panel-line)', padding: '4px 0' }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <Tag c={colour(p)}>{pick(PROGRAM_STATES, ro ? 'ro' : 'en')[p.unreachable ? 'unknown' : p.status] ?? p.status}</Tag>
        <span style={{ ...mono, wordBreak: 'break-all' }}>{p.command}</span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
          <button className="tool-btn" aria-expanded={open === p.id} aria-label={`${open === p.id ? (ro ? 'ascunde ce a scris' : 'hide the output of') : (ro ? 'arată ce a scris' : 'show the output of')} ${p.id}`}
            onClick={() => setOpen(open === p.id ? null : p.id)}>{ro ? 'ce a scris' : 'output'}</button>
          {p.status === 'running' && <button className="tool-btn" disabled={busy === p.id} aria-label={`${ro ? 'oprește' : 'stop'} ${p.id}`} onClick={() => ask(p, 'stop')}>{ro ? 'oprește' : 'stop'}</button>}
          <button className="tool-btn" disabled={busy === p.id} aria-label={`${ro ? 'cere din nou' : 'ask again for'} ${p.id}`} onClick={() => ask(p, 'restart')}>
            {ro ? 'pornește din nou…' : 'start again…'}</button>
        </span>
      </div>
      <div style={{ ...noteS, color: 'var(--ink-2)' }}>{programWords(p, now, ro)} <span style={mono}>{p.elsewhere ? `${p.target}:` : ''}{p.cwd}</span></div>
      {open === p.id && <ProgramOutput program={p} ro={ro} />}
    </div>)}
  </Card>;
}
