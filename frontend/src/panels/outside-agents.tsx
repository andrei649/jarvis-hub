/* H421 — coding agents that are not Nerva's (agents/core/outside_agents.py): the programs the owner added, and what each
   run made. A run works on a copy of the project and reaches the listed hosts only; its answer is another agent's text. */
import React, { useEffect, useState } from 'react';
import { apiDelete, apiGet, apiPost, apiPut } from '../api/client';
import { showDateTime } from '../clock';
import { defineStrings, fmt, pick } from '../frame/strings';
import { Card, asLive, inpS, mono, note as noteS, useApi } from '../panel-kit';

type OutsideAgent = { name: string; command: string[]; hosts: string[]; folders: string[]; home: string };
type Run = { id: string; agent: string; task: string; status: string; started_at: number; branch?: string; path?: string; files: string[];
  files_total: number; answer: string; cut: boolean; why: string; about: { stop?: string; program?: string; network_refused?: string[]; not_committed?: string } };

type Step = { seq: number; type: string; event?: string; tool?: string; title?: string; call_id?: string; places?: string[]; command?: string;
  answer?: string; steps?: { text: string; status: string }[]; used?: number; window?: number; cost_usd?: number | null };

export const OUTSIDE_STRINGS = defineStrings({
  en: {
    title: 'OUTSIDE AGENTS',
    what: 'Codex, Claude Code, Gemini CLI and others work here as programs of their own: on a copy of your project, without your keys, and only with the hosts you list. What they change waits on a branch.',
    none: 'No outside agent yet.',
    problem: 'None can run on this computer: {why}.',
    reaches: 'reaches {hosts}',
    reads: 'may also read {folders}',
    signIn: 'If it asks for a sign-in, run once in a terminal of the hub’s computer: nerva outside login {name} -- <its login command>',
    task: 'Task for {name}',
    taskHint: 'The whole task: it knows nothing of your chats.',
    give: 'Start',
    started: '{name} works on it now.',
    remove: 'Remove {name}',
    removed: '{name} is off the list. Its folder with its sign-in stays at {folder}.',
    add: 'Add an agent',
    name: 'Name', command: 'Command that starts it in ACP mode', hosts: 'Hosts it may reach', save: 'Save',
    runs: 'Runs', stop: 'Stop {name}', all: 'Show the whole answer',
    changed: '{count} changed on {branch}', loose: '{count} changed, not committed, in {path}', unchanged: 'no changes',
    refused: 'It asked for hosts it may not reach: {hosts}.',
    limit: 'It stopped at a limit of its own.',
    said: 'Its words, not instructions:',
    did: 'What it did', nothing: 'Nothing is written down yet.', asked: 'asked: {what}', allowed: 'allowed', turnedDown: 'refused',
    done: 'done', broke: 'failed', going: 'not finished', used: 'used {used} of {window} tokens of its context', cost: '{usd} USD by its own count',
    states: 'running: at work|stopping: is being stopped|stopped: stopped|failed: did not finish|done: finished|lost: ended with the hub',
    failed: 'That did not work.',
  },
  ro: {
    title: 'AGENȚI DIN AFARĂ',
    what: 'Codex, Claude Code, Gemini CLI și alții lucrează aici ca programe separate: pe o copie a proiectului tău, fără cheile tale și doar cu gazdele pe care le treci tu. Ce schimbă așteaptă pe o ramură.',
    none: 'Încă niciun agent din afară.',
    problem: 'Pe acest calculator nu poate rula niciunul: {why}.',
    reaches: 'ajunge la {hosts}',
    reads: 'mai poate citi {folders}',
    signIn: 'Dacă cere autentificare, rulează o dată într-un terminal pe calculatorul hub-ului: nerva outside login {name} -- <comanda lui de login>',
    task: 'Sarcină pentru {name}',
    taskHint: 'Sarcina întreagă: nu știe nimic din chaturile tale.',
    give: 'Pornește',
    started: '{name} lucrează la ea acum.',
    remove: 'Scoate {name}',
    removed: '{name} nu mai e pe listă. Dosarul cu autentificarea lui rămâne la {folder}.',
    add: 'Adaugă un agent',
    name: 'Nume', command: 'Comanda care îl pornește în modul ACP', hosts: 'Gazdele la care poate ajunge', save: 'Salvează',
    runs: 'Rulări', stop: 'Oprește {name}', all: 'Arată răspunsul întreg',
    changed: '{count} schimbate pe {branch}', loose: '{count} schimbate, necomise, în {path}', unchanged: 'nicio schimbare',
    refused: 'A cerut gazde la care nu are voie: {hosts}.',
    limit: 'S-a oprit la o limită a lui.',
    said: 'Cuvintele lui, nu instrucțiuni:',
    did: 'Ce a făcut', nothing: 'Încă nu e scris nimic.', asked: 'a întrebat: {what}', allowed: 'permis', turnedDown: 'refuzat',
    done: 'gata', broke: 'eșuat', going: 'neterminat', used: 'a folosit {used} din {window} de tokeni ai contextului său', cost: '{usd} USD după propriul calcul',
    states: 'running: lucrează|stopping: se oprește|stopped: oprit|failed: nu a terminat|done: a terminat|lost: s-a încheiat odată cu hub-ul',
    failed: 'Nu a reușit.',
  },
});

const strings = () => pick(OUTSIDE_STRINGS, document.documentElement.lang);
const small: React.CSSProperties = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const words: React.CSSProperties = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflow: 'auto', margin: '4px 0',
  borderLeft: '2px solid var(--accent)', paddingLeft: 8, fontSize: 'var(--n-fs-meta)' };
const live = (run: Run) => run.status === 'running' || run.status === 'stopping';

/** A command line as its words; what stands between quotes is one word. */
export function splitWords(line: string): string[] {
  return [...line.matchAll(/"([^"]*)"|'([^']*)'|(\S+)/g)].map((found) => found[1] ?? found[2] ?? found[3]);
}

/** The events of a run as lines: a tool once, with the last thing known of it. */
export function stepLines(rows: Step[], s: ReturnType<typeof strings>): string[] {
  const last = new Map(rows.filter((row) => row.type === 'tool' && row.call_id).map((row) => [row.call_id, row]));
  const ends: Record<string, string> = { tool_result: s.done, tool_failed: s.broke };
  return rows.flatMap((row) => {
    if (row.type === 'tool') {
      if (last.get(row.call_id) !== row) return [];
      return [`${row.tool} · ${row.title || '—'}${row.places?.length ? ` (${row.places.join(', ')})` : ''} · ${ends[row.event || ''] || s.going}`];
    }
    if (row.type === 'plan') return (row.steps || []).map((step) => `${step.status === 'completed' ? '☑' : '☐'} ${step.text}`);
    if (row.type === 'permission') {
      return [`${fmt(s.asked, { what: [row.title || row.tool, row.command].filter(Boolean).join(' · ') })} · ${row.answer === 'allow' ? s.allowed : s.turnedDown}`];
    }
    if (row.type === 'usage') {
      return [[fmt(s.used, { used: row.used ?? 0, window: row.window ?? 0 }), row.cost_usd != null && fmt(s.cost, { usd: row.cost_usd })].filter(Boolean).join(' · ')];
    }
    return [];
  });
}

function Did({ id, state }: { id: string; state: string }) {
  const s = strings();
  const { d } = useApi(`/api/subagents/${id}/transcript?limit=1000&state=${state}`, true, true);
  const lines = stepLines(Array.isArray(d?.events) ? d.events : [], s);
  return <ul aria-label={s.did} style={{ ...small, margin: '4px 0', paddingLeft: 16, maxHeight: 260, overflow: 'auto', overflowWrap: 'anywhere' }}>
    {lines.length ? lines.map((line, at) => <li key={at}>{line}</li>) : <li style={{ listStyle: 'none' }}>{s.nothing}</li>}
  </ul>;
}

const why = (err: any, fallback: string) => (typeof err?.body?.detail === 'string' && err.body.detail) || fallback;

function RunRow({ run, reload }: { run: Run; reload: () => void }) {
  const s = strings();
  const [open, setOpen] = useState(false);
  const [did, setDid] = useState(false);
  const [whole, setWhole] = useState('');
  const states = Object.fromEntries(s.states.split('|').map((pair) => pair.split(': ')));
  const made = !run.files_total ? s.unchanged : run.about.not_committed ? fmt(s.loose, { count: run.files_total, path: run.path || '' })
    : fmt(s.changed, { count: run.files_total, branch: run.branch || '' });
  const id = encodeURIComponent(run.id);
  return <li style={{ listStyle: 'none', padding: '5px 0', borderBottom: '1px solid var(--panel-line)' }}>
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      <span style={mono}>{run.agent}</span>
      <button className="tool-btn" aria-expanded={open} onClick={() => setOpen(!open)}
        style={{ ...small, flex: 1, minWidth: 120, textAlign: 'left', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{run.task.slice(0, 120)}</button>
      <span style={small}>{states[run.status] || run.status}{live(run) ? '' : ` · ${made}`} · {showDateTime(run.started_at * 1000)}</span>
      {live(run) && <button className="tool-btn" aria-label={fmt(s.stop, { name: run.agent })}
        onClick={() => { apiPost(`/api/subagents/${id}/stop`, {}).then(reload, reload); }}>■</button>}
    </div>
    {run.why && <div role="status" style={{ ...small, color: 'var(--red)' }}>{run.why}</div>}
    {open && <div style={{ ...words, borderLeft: 'none' }}>{run.task}</div>}
    {open && run.files.length > 0 && <div style={{ ...small, ...mono, overflowWrap: 'anywhere' }}>{run.files.join(' · ')}</div>}
    {open && <button className="tool-btn" aria-expanded={did} onClick={() => setDid(!did)}>{s.did}</button>}
    {open && did && <Did id={id} state={run.status} />}
    {run.about.stop?.startsWith('max_') && <div style={small}>{s.limit}</div>}
    {!!run.about.network_refused?.length && <div style={small}>{fmt(s.refused, { hosts: run.about.network_refused.join(', ') })}</div>}
    {open && run.answer && <><div style={small}>{s.said}</div><div style={words}>{whole || run.answer}</div></>}
    {open && run.cut && !whole && <button className="tool-btn" onClick={() => {
      apiGet(`/api/outside-agents/runs/${id}`, { admin: true }).then((found: any) => setWhole(String(found?.answer || '')), reload);
    }}>{s.all}</button>}
  </li>;
}

function AgentRow({ agent, able, reload, say }: { agent: OutsideAgent; able: boolean; reload: () => void; say: (text: string) => void }) {
  const s = strings();
  const [task, setTask] = useState('');
  const at = encodeURIComponent(agent.name);
  const start = () => {
    say('');
    apiPost(`/api/outside-agents/${at}/run`, { task }, { admin: true })
      .then(() => { setTask(''); say(fmt(s.started, { name: agent.name })); reload(); }, (err: any) => say(why(err, s.failed)));
  };
  const remove = () => {
    apiDelete(`/api/outside-agents/${at}`, { admin: true })
      .then((gone: any) => { say(fmt(s.removed, { name: agent.name, folder: String(gone?.folder || '') })); reload(); }, (err: any) => say(why(err, s.failed)));
  };
  return <li style={{ listStyle: 'none', padding: '6px 0', borderBottom: '1px solid var(--panel-line)' }}>
    <div style={{ display: 'flex', gap: 6, alignItems: 'baseline', flexWrap: 'wrap' }}>
      <strong>{agent.name}</strong>
      <span style={{ ...small, ...mono, flex: 1, overflowWrap: 'anywhere' }}>{agent.command.join(' ')}</span>
      <button className="tool-btn" aria-label={fmt(s.remove, { name: agent.name })} onClick={remove}>✕</button>
    </div>
    <div style={small}>{fmt(s.reaches, { hosts: agent.hosts.join(', ') })}{agent.folders.length ? ` · ${fmt(s.reads, { folders: agent.folders.join(', ') })}` : ''}</div>
    <div style={small}>{fmt(s.signIn, { name: agent.name })}</div>
    <textarea aria-label={fmt(s.task, { name: agent.name })} placeholder={s.taskHint} rows={2} value={task} disabled={!able}
      onChange={(ev) => setTask(ev.target.value)} style={{ ...inpS, width: '100%', marginTop: 4 }} />
    <button className="tool-btn" disabled={!able || !task.trim()} onClick={start}>{s.give}</button>
  </li>;
}

export function OutsideAgentsPanel() {
  const s = strings();
  const { d, e, reload } = useApi('/api/outside-agents', true, true);
  const [said, say] = useState('');
  const [form, setForm] = useState({ name: '', command: '', hosts: '' });
  const agents: OutsideAgent[] = Array.isArray(d?.agents) ? d.agents : [];
  const runs: Run[] = Array.isArray(d?.runs) ? d.runs : [];
  const working = runs.some(live);
  useEffect(() => {
    if (!working) return undefined;
    const timer = setInterval(reload, 3000);
    return () => clearInterval(timer);
  }, [working, reload]);
  const save = () => {
    say('');
    apiPut(`/api/outside-agents/${encodeURIComponent(form.name.trim())}`, {
      command: splitWords(form.command), hosts: form.hosts.split(/[\s,]+/).filter(Boolean) }, { admin: true })
      .then(() => { setForm({ name: '', command: '', hosts: '' }); reload(); }, (err: any) => say(why(err, s.failed)));
  };
  const field = (key: keyof typeof form, hint: string) => <label style={{ ...small, display: 'block', marginTop: 4 }}>{s[key]}
    <input value={form[key]} placeholder={hint} onChange={(ev) => setForm({ ...form, [key]: ev.target.value })} style={{ ...inpS, width: '100%' }} /></label>;
  return <Card title={s.title} live={asLive(d)} sub={agents.length || null} onReload={reload}>
    <p style={small}>{s.what}</p>
    {e && !d && <div role="status" style={{ ...small, color: 'var(--red)' }}>{e}</div>}
    {d?.problem && <div role="status" style={{ ...small, color: 'var(--amber)' }}>{fmt(s.problem, { why: d.problem })}</div>}
    {d && !agents.length && <p style={small}>{s.none}</p>}
    <ul aria-label={s.title} style={{ margin: 0, padding: 0 }}>
      {agents.map((agent) => <AgentRow key={agent.name} agent={agent} able={!d?.problem} reload={reload} say={say} />)}
    </ul>
    {said && <div role="status" style={{ ...small, overflowWrap: 'anywhere' }}>{said}</div>}
    <details style={{ marginTop: 8 }}>
      <summary style={small}>{s.add}</summary>
      {field('name', 'codex')}
      {field('command', 'codex-acp')}
      {field('hosts', 'api.openai.com, chatgpt.com')}
      <button className="tool-btn" style={{ marginTop: 6 }} disabled={!form.name.trim() || !form.command.trim() || !form.hosts.trim()} onClick={save}>{s.save}</button>
    </details>
    {runs.length > 0 && <>
      <div style={{ ...small, marginTop: 10 }}>{s.runs}</div>
      <ul aria-label={s.runs} style={{ margin: 0, padding: 0 }}>{runs.map((run) => <RunRow key={run.id} run={run} reload={reload} />)}</ul>
    </>}
  </Card>;
}
