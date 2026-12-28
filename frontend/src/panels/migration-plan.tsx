/* MOVE IN — the plan of a move from Hermes, OpenClaw, Claude Code or Codex (H642;
   agents/core/routers/migration.py).

   The hub reads the assistants installed in its own account's home folder; this page sends it no
   path. Reading the plan writes nothing. "Bring over" sends the ids of the ticked lines with the
   digest of the plan they were read in, and a plan that says something else by now is refused.
   What comes over waits for a second yes in the page each part names. A copied key is never
   ticked for the owner, and neither is a line whose text looks like an order to an assistant. */
import React, { useState } from 'react';
import { useApi, arr, note as noteS, notDone, Card, Row, State, Tag, type Said, SaidLine } from '../panel-kit';
import { apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { navigateHud } from '../hud-routing';
import { showDateTime } from '../clock';

type Line = {
  id: string; section: string; source: string; name: string; status: string; selectable: boolean; reason: string;
  details: string[]; left_behind: string[]; flags: string[];
};
type Source = { id: string; label: string; root: string };
/* Found and not read: its folder is a link. The hub says so and what to do. */
type NotRead = Source & { reason: string };
type Plan = { plan: string; home: string; sources: Source[]; sections: { id: string; next: string }[]; items: Line[]; max_cards: number };
type RunItem = { id: string; section: string; source: string; name: string; state: string; reason: string; now: string };
type Run = { id: string; started_at: string; sources: string[]; chosen: number; undoable: boolean; items: RunItem[] };

const TITLES: Record<string, string> = {
  skills: 'Skills', persona: 'Persona', memory: 'Memory', mcp: 'MCP servers', permissions: 'Permissions', schedules: 'Schedules',
  tokens: 'Keys',
};
/* Where the second yes is given. */
const PLACES: Record<string, [string, string]> = {
  skills: ['pending-skills', 'Pending skills'], memory: ['long-term-memory', 'Long-term memory'], mcp: ['mcp', 'MCP servers'],
  permissions: ['decision-inbox', 'Decision inbox'], schedules: ['jobs', 'Jobs'],
};
const NAMES: Record<string, string> = { hermes: 'Hermes', openclaw: 'OpenClaw', 'claude-code': 'Claude Code', codex: 'Codex' };
const STATUS: Record<string, [string, string]> = {
  new: ['var(--green)', 'new'], changed: ['var(--amber)', 'changed there'], unchanged: ['', 'already here'],
  conflict: ['var(--amber)', 'conflict'], left_out: ['', 'stays there'],
};
const STATE: Record<string, [string, string]> = {
  done: ['var(--green)', 'brought over'], failed: ['var(--red)', 'not brought over'], interrupted: ['var(--amber)', 'cut short'],
  undone: ['', 'undone'], kept: ['var(--amber)', 'not undone'],
};

const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };
const wrap = { minWidth: 0, overflowWrap: 'anywhere' as const, whiteSpace: 'pre-wrap' as const };

/* The hub's own sentence when it sent one. */
const refused = (what: string, err: any) => {
  const message = err?.body?.message;
  return typeof message === 'string' && message ? message : notDone(what, err);
};

export const tickedAtFirst = (line: Line) => line.selectable && line.status === 'new' && line.section !== 'tokens' && !line.flags.length;

function About({ line }: { line: Line }) {
  return <>
    <span style={quiet}> · from {NAMES[line.source] || line.source}</span>
    {line.reason && <span style={quiet}> · {line.reason}</span>}
    {line.flags.length > 0 && <div style={{ ...quiet, color: 'var(--amber)' }}>Its text looks like an order to an assistant ({line.flags.join(', ')}). Read it before you bring it over.</div>}
    {line.details.map((text, at) => <div key={at} style={quiet}>{text}</div>)}
    {line.left_behind.length > 0 && <div style={quiet}>Stays behind: {line.left_behind.join(', ')}</div>}
  </>;
}

function Section({ id, next, lines, ticked, tick }: {
  id: string; next: string; lines: Line[]; ticked: Set<string>; tick: (ids: string[], on: boolean) => void;
}) {
  const open = lines.filter((line) => line.selectable);
  const closed = lines.filter((line) => !line.selectable);
  const all = open.length > 0 && open.every((line) => ticked.has(line.id));
  return (
    <section aria-label={TITLES[id] || id} style={{ marginTop: 12 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
        <span style={{ fontWeight: 600 }}>{TITLES[id] || id}</span>
        {open.length > 1 && <label style={quiet}><input type="checkbox" aria-label={`All of ${TITLES[id] || id}`} checked={all}
          onChange={(ev) => tick(open.map((line) => line.id), ev.target.checked)} /> all {open.length}</label>}
      </div>
      {open.length > 0 && <div style={quiet}>{next}</div>}
      {open.map((line) => (
        <Row key={line.id}>
          <label style={{ ...wrap, flex: 1 }}>
            <input type="checkbox" checked={ticked.has(line.id)} aria-label={`${line.name}, from ${NAMES[line.source] || line.source}`}
              onChange={(ev) => tick([line.id], ev.target.checked)} />{' '}
            <Tag c={STATUS[line.status]?.[0]}>{STATUS[line.status]?.[1] || line.status}</Tag> <bdi>{line.name}</bdi>
            <About line={line} />
          </label>
        </Row>
      ))}
      {closed.length > 0 && <details>
        <summary style={quiet}>{closed.length} not offered</summary>
        {closed.map((line) => (
          <Row key={line.id}><div style={{ ...wrap, flex: 1 }}>
            <Tag c={STATUS[line.status]?.[0]}>{STATUS[line.status]?.[1] || line.status}</Tag> <bdi>{line.name}</bdi>
            <About line={line} />
          </div></Row>
        ))}
      </details>}
    </section>
  );
}

function Places({ items }: { items: RunItem[] }) {
  const found = Object.keys(PLACES).filter((id) => items.some((item) => item.section === id && item.state === 'done'));
  if (!found.length) return null;
  return <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 6 }}>
    <span style={quiet}>Look at them in</span>
    {found.map((id) => <button key={id} type="button" className="tool-btn" onClick={() => navigateHud(`/v2/console/${PLACES[id][0]}`)}>{PLACES[id][1]}</button>)}
  </div>;
}

function Import({ run, busy, undo }: { run: Run; busy: boolean; undo: (run: Run) => Promise<unknown> }) {
  const at = showDateTime(run.started_at) || run.id;
  const count = (state: string) => run.items.filter((item) => item.state === state).length;
  const said = Object.keys(STATE).filter(count).map((state) => `${count(state)} ${STATE[state][1]}`).join(', ');
  return (
    <section aria-label={`Import of ${at}`} style={{ marginTop: 8 }}>
      <Row>
        <span style={{ flex: 1, ...wrap }}>{at} · {run.sources.map((id) => NAMES[id] || id).join(', ')} · {said}</span>
        {run.undoable && <ConfirmAction tier={RISK_TIER.REVERSIBLE} label="Undo this import" ariaLabel={`Undo the import of ${at}`} armedLabel="undo it"
          prompt="Takes out what it brought over, also what you approved since. What was changed since stays."
          disabled={busy} onConfirm={() => undo(run)} />}
      </Row>
      <details>
        <summary style={quiet}>{run.items.length} of {run.chosen} lines</summary>
        {run.items.map((item) => (
          <Row key={item.id}><div style={{ ...wrap, flex: 1 }}>
            <Tag c={STATE[item.state]?.[0]}>{STATE[item.state]?.[1] || item.state}</Tag> {TITLES[item.section] || item.section} · <bdi>{item.name}</bdi>
            {item.now && <span style={quiet}> · {item.now}</span>}
            {item.reason && <span style={{ ...quiet, color: 'var(--amber)' }}> · {item.reason}</span>}
          </div></Row>
        ))}
      </details>
      <Places items={run.items} />
    </section>
  );
}

export function MigrationPanel() {
  const found = useApi('/api/admin/migration/sources', true, true);
  const made = useApi('/api/admin/migration/runs', true, true);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState('');
  const [said, setSaid] = useState<Said>(null);
  const sources: Source[] = arr(found.d, 'sources');
  const notRead: NotRead[] = arr(found.d, 'not_read');
  const runs: Run[] = arr(made.d, 'runs');

  const read = async () => {
    setBusy('plan'); setSaid(null); setPlan(null);
    try {
      const next = await apiPost('/api/admin/migration/plan', {}, { admin: true }) as Plan;
      setPlan(next);
      setTicked(new Set(next.items.filter(tickedAtFirst).map((line) => line.id)));
    } catch (err) {
      setSaid({ bad: true, text: refused('The plan was not read', err) });
    } finally { setBusy(''); }
  };
  const tick = (ids: string[], on: boolean) => setTicked((before) => {
    const next = new Set(before);
    ids.forEach((id) => (on ? next.add(id) : next.delete(id)));
    return next;
  });
  const bring = async () => {
    if (!plan) return;
    setBusy('apply'); setSaid(null);
    try {
      const run = await apiPost('/api/admin/migration/apply', { plan: plan.plan, ids: [...ticked] }, { admin: true }) as Run;
      const done = run.items.filter((item) => item.state === 'done').length;
      const missing = run.items.length - done;
      setSaid({ bad: missing > 0, text: `${done} brought over${missing ? `, ${missing} not: open the import below to see why` : ''}. Nothing of it is in use until you approve it.` });
      setPlan(null);
    } catch (err: any) {
      setSaid({ bad: true, text: refused('Nothing was brought over', err) });
      if (err?.body?.error === 'plan_changed') setPlan(null);
    } finally { setBusy(''); made.reload(); }
  };
  const undo = async (run: Run) => {
    setBusy('undo'); setSaid(null);
    try {
      const after = await apiPost(`/api/admin/migration/runs/${encodeURIComponent(run.id)}/undo`, {}, { admin: true }) as Run;
      const kept = after.items.filter((item) => item.state === 'kept').length;
      setSaid({ bad: kept > 0, text: kept ? `Undone, except ${kept}: open the import below to see why.` : 'Undone. Everything it brought over is out again.' });
      setPlan(null);
    } catch (err) {
      setSaid({ bad: true, text: refused('Not undone', err) });
    } finally { setBusy(''); made.reload(); }
  };

  const cards = plan ? plan.items.filter((line) => line.section === 'permissions' && ticked.has(line.id)).length : 0;
  return (
    <Card title="Move in" sub="from another assistant" onReload={() => { found.reload(); made.reload(); }}>
      <p style={{ marginTop: 0 }}>Read what Hermes, OpenClaw, Claude Code or Codex keeps on this computer, tick what you want, and approve it again here. Reading changes nothing, there or here.</p>
      <State e={found.e} loading={found.loading && !found.d} n={found.d ? 1 : 0} />
      {found.d && sources.length === 0 && notRead.length === 0 && <div role="status" style={quiet}>None of them is installed in {found.d.home}, the home folder of the account Nerva runs as.</div>}
      {sources.map((source) => <Row key={source.id}><span style={wrap}>{source.label} <span style={quiet}>{source.root}</span></span></Row>)}
      {notRead.map((source) => <Row key={source.id}><span style={wrap}>{source.label} <Tag c="var(--amber)">not read</Tag> <span style={quiet}>{source.reason}</span></span></Row>)}
      {sources.length > 0 && <button type="button" className="tool-btn" disabled={!!busy} onClick={read}>{busy === 'plan' ? 'Reading…' : plan ? 'Read the plan again' : 'Read the plan'}</button>}
      <SaidLine said={said} />
      {plan && plan.items.length === 0 && <div role="status" style={quiet}>There is nothing in them to bring over.</div>}
      {plan && plan.sections.map(({ id, next }) => {
        const lines = plan.items.filter((line) => line.section === id);
        return lines.length > 0 && <Section key={id} id={id} next={next} lines={lines} ticked={ticked} tick={tick} />;
      })}
      {plan && plan.items.some((line) => line.selectable) && <div style={{ marginTop: 12 }}>
        {cards > plan.max_cards && <div role="status" style={{ ...quiet, color: 'var(--amber)' }}>Choose at most {plan.max_cards} permissions at once: each is a card you decide.</div>}
        <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={busy === 'apply' ? 'Bringing over…' : `Bring over ${ticked.size}`} armedLabel="bring them over"
          prompt="Nothing connects, runs or stops asking until you approve it. You can undo the import."
          disabled={!!busy || ticked.size === 0 || cards > plan.max_cards} onConfirm={bring} />
      </div>}
      <section aria-label="Imports made here" style={{ marginTop: 14 }}>
        <div style={{ fontWeight: 600 }}>Imports made here</div>
        <State e={made.e} loading={made.loading && !made.d} n={made.d ? 1 : 0} />
        {made.d && runs.length === 0 && <div style={quiet}>None yet.</div>}
        {runs.map((run) => <Import key={run.id} run={run} busy={!!busy} undo={undo} />)}
        {made.d && made.d.total > runs.length && <div style={quiet}>The newest {runs.length} of {made.d.total}.</div>}
      </section>
      <p style={quiet}>Conversations move separately: Sessions, Move chats from Hermes. Rules kept inside a project&apos;s own folder, or set for the whole computer by its administrator, are not read.</p>
    </Card>
  );
}
