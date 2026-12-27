// @ts-nocheck
/* H197 — the sub-agent spawn tree of the Sub-agents page.

   `GET /api/subagents` (user token) answers a flat list. Here it becomes a tree: a child stands
   under the sub-agent that started it, one that went on (after your answer, or after an
   interruption) under the run it continues, and the children of one batch under one header.
   The newest stand first. Each has a status sign, a line that says what it is doing now, and the
   number of files it touched; the paths come from the admin transcript route, when asked. */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet } from '../api/client';
import { showTime } from '../clock';
import { note as noteS, mono, refusalReason } from '../panel-kit';

const SMALL = { fontSize: 'var(--n-fs-meta)' };
const ACTIVE = new Set(['running', 'stopping', 'waiting']);
const SIGNS = { running: '●', stopping: '◌', waiting: '?', done: '✓', failed: '✕', stopped: '■', resumed: '↷', lost: '!' };
/** Ended children shown before "show all". One that is at work is always shown. */
export const ENDED_SHOWN = 20;

export const running = (s) => s.status === 'running' || s.status === 'stopping';
export const statusColor = (s) => (s === 'done' ? 'var(--green)' : s === 'failed' ? 'var(--red)' : 'var(--amber)');

/** The tree: `[{kind: 'spawn', spawn, children}, {kind: 'batch', id, size, nodes}]`, newest first. */
export function buildSpawnTree(spawns) {
  const nodes = new Map(), byDelegation = new Map();
  spawns.forEach((spawn, i) => {
    const node = { kind: 'spawn', key: spawn.id || `row-${i}`, spawn, at: Number(spawn.created_at) || 0, order: i, below: [] };
    nodes.set(node.key, node);
    if (spawn.delegation_id) byDelegation.set(spawn.delegation_id, node);
  });
  const roots = [];
  nodes.forEach((node) => {
    const above = byDelegation.get(node.spawn.resumed_from) || nodes.get(node.spawn.parent);
    // A row stands only under an earlier one, so a list that names itself in a circle still ends.
    (above && above.order < node.order ? above.below : roots).push(node);
  });
  const grouped = (row) => {
    const out = [], batches = new Map();
    row.forEach((node) => {
      node.children = grouped(node.below);
      const { batch_id: id, batch_size: size } = node.spawn;
      if (!id || !(size > 1) || node.spawn.resumed_from) { out.push(node); return; }
      let batch = batches.get(id);
      if (!batch) { batch = { kind: 'batch', key: id, size, nodes: [], order: node.order }; batches.set(id, batch); out.push(batch); }
      batch.nodes.push(node);
    });
    return out.sort((a, b) => b.order - a.order);
  };
  return grouped(roots);
}

const atWork = (node) => (node.kind === 'batch' ? node.nodes.some(atWork)
  : ACTIVE.has(node.spawn.status) || node.children.some(atWork));

/** What a running child is doing, in words. */
export function liveLine(s) {
  const live = s.live || {};
  if (live.type === 'tool' && live.tool) {
    return live.event === 'tool_result' || live.event === 'tool_failed'
      ? `asking its model, after ${live.tool} (${live.status || 'ended'})` : `running ${live.tool}`;
  }
  if (live.type === 'steer') return 'has your guidance';
  if (live.type === 'stalled') return 'shows no activity';
  return live.turn > 1 ? `asking its model, turn ${live.turn}` : 'asking its model';
}

const money = (n) => `$${n > 0 && n < 0.01 ? n.toFixed(4) : n.toFixed(2)}`;
const seconds = (n) => (n < 120 ? `${Math.round(n)} s` : `${Math.round(n / 60)} min`);

/** H608 — what a child has used of what it may use: its time, turns, tokens and money. The money is
    counted against its limit with what is set aside for a request that is not billed yet. */
export function budgetLine(s, now = Date.now()) {
  const limits = s.limits, used = s.used;
  if (!limits || !used) return '';
  const time = seconds(Math.max(0, (s.finished_at || now / 1000) - (s.created_at || 0)));
  const of = (limit, say) => (limit == null ? '' : ` of ${say(limit)}`);
  const tokens = (used.input_tokens || 0) + (used.output_tokens || 0);
  const parts = [`${time}${of(limits.timeout_seconds, seconds)}`];
  if (used.turns > 0) parts.push(`${used.turns}${of(limits.max_turns, String)} model turns`);
  else if (used.model_calls > 0) parts.push(`${used.model_calls} model call${used.model_calls > 1 ? 's' : ''}`);
  if (tokens > 0) parts.push(`${tokens.toLocaleString('en-US')} tokens`);
  if (limits.max_cost_usd != null) parts.push(`${money(used.spent_usd || 0)} of ${money(limits.max_cost_usd)}`);
  else if (used.cost_usd > 0) parts.push(money(used.cost_usd));
  if (used.model_calls > 0 && used.complete === false && !running(s)) parts.push('not all of it was reported');
  return parts.join(' · ');
}

const STATES = {
  read: 'read', changed: 'changed', unsure: 'may have changed', waiting: 'waits for your answer', running: 'approved, not finished',
  ran: 'done', failed: 'approved, but it failed', refused: 'you refused it; nothing changed', withdrawn: 'withdrawn; nothing changed',
  expired: 'nobody answered; nothing changed', gone: 'what became of it is no longer on record',
};
const OPS = { read: 'read', search: 'found by a search', write: 'write', patch: 'edit', delete: 'delete', command: 'command in this folder',
  folder: 'folder changed by a command', worktree: 'changed in its own worktree' };

/** One file row, as a sentence of its own: what was done, and what became of it. */
export function fileLine(f) {
  const op = OPS[f.op] || f.op;
  const state = f.op === 'read' || f.op === 'search' || ((f.op === 'folder' || f.op === 'worktree') && f.state === 'changed')
    ? '' : ` · ${STATES[f.state] || f.state}`;
  return `${op}${f.task_id ? ` #${f.task_id}` : ''}${state}`;
}

/** The files a child touched (admin). While it runs they are read again with the register. */
export function ChildFiles({ spawn, tick = null }) {
  const id = spawn.id;
  const [open, setOpen] = useState(false);
  const [got, setGot] = useState(null);
  const [error, setError] = useState('');
  const request = useRef(0);
  const read = () => {
    const mine = ++request.current;
    apiGet(`/api/subagents/${encodeURIComponent(id)}/transcript?after=0&limit=1`, { admin: true })
      .then((r) => { if (mine === request.current) { setGot(r || {}); setError(''); } })
      .catch((err) => { if (mine === request.current) { setGot(null); setError(`refused · ${refusalReason(err, 'files unavailable')}`); } });
  };
  // `tick` moves with every read of the register: every two seconds while a child is at work.
  useEffect(() => { if (open) read(); }, [open, tick, spawn.status, spawn.files_total]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { ++request.current; }, []);
  const files = got && Array.isArray(got.files) ? got.files : [];
  return <>
    <button className="tool-btn" aria-expanded={open} title="show the files this sub-agent touched"
      onClick={() => setOpen(!open)}>files{spawn.files_total == null ? '' : ` · ${spawn.files_total}`}</button>
    {open && (
      <div style={{ flexBasis: '100%', ...SMALL }}>
        {error && <div role="alert" style={{ color: 'var(--red)' }}>{error}</div>}
        {!error && !got && <div>loading files…</div>}
        {got && files.length === 0 && <div>{got.files_unknown ? 'no list of its files was kept'
          : 'no file yet: it read, searched and asked to change none with the file tools'}</div>}
        {files.length > 0 && (
          <ul aria-label={`files of ${id}`} style={{ listStyle: 'none', margin: '2px 0', padding: 0 }}>
            {files.map((f, i) => (
              <li key={`${f.op}:${f.path}:${f.task_id ?? i}`} style={{ overflowWrap: 'anywhere' }}>
                <span style={{ ...mono, ...SMALL }}>{f.path}</span>{' '}
                <span style={{ color: f.state === 'failed' ? 'var(--red)' : 'var(--ink-2)' }}>{fileLine(f)}</span>
              </li>
            ))}
          </ul>
        )}
        {got && got.files_more && <div>it read more files than are listed here</div>}
      </div>
    )}
  </>;
}

function Meta({ spawn, tick }) {
  const s = spawn;
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', margin: '0 0 6px 8px', ...SMALL, color: 'var(--ink-2)' }}>
      {running(s) && (
        <span aria-label={`what ${s.id} is doing`} style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
          {liveLine(s)}{s.live && s.live.at ? ` · since ${showTime(s.live.at * 1000)}` : ''}
          {s.live_text ? <> · <q>{s.live_text}</q></> : null}
        </span>
      )}
      {budgetLine(s) && <span aria-label={`what ${s.id} has used`}>{budgetLine(s)}</span>}
      {(s.status === 'stopping' || s.threads_running > 0) && <span>has not ended yet: its place stays taken until it has</span>}
      {s.resumed_from && <span>goes on from an earlier run</span>}
      {s.resumed_by && s.status !== 'resumed' && <span>it went on once, as {s.resumed_by}</span>}
      <ChildFiles spawn={s} tick={tick} />
    </div>
  );
}

const count = (nodes, status) => nodes.filter((n) => n.spawn.status === status).length;

/** The tree. *row* draws the panel's own line of one child (buttons, tags) and *after* what
    belongs directly under it. */
export function SpawnTree({ spawns, tick, row, after }) {
  const [all, setAll] = useState(false);
  const tree = buildSpawnTree(spawns);
  let ended = 0;
  const shown = all ? tree : tree.filter((node) => atWork(node) || ++ended <= ENDED_SHOWN);
  const draw = (node) => {
    if (node.kind === 'batch') {
      const states = ['running', 'stopping', 'waiting', 'done', 'failed', 'stopped', 'resumed']
        .map((s) => [count(node.nodes, s), s]).filter(([n]) => n > 0).map(([n, s]) => `${n} ${s}`).join(' · ');
      return (
        <li key={`batch-${node.key}`}>
          <div style={{ ...noteS, ...SMALL, color: 'var(--ink-2)', marginTop: 4 }}>batch of {node.size} · {states}</div>
          <ul aria-label={`batch of ${node.size}`} style={NESTED}>{[...node.nodes].sort((a, b) => a.order - b.order).map(draw)}</ul>
        </li>
      );
    }
    const s = node.spawn;
    return (
      <li key={node.key}>
        {row(s, <span aria-hidden="true" style={{ color: statusColor(s.status) }}>{SIGNS[s.status] || '·'}</span>)}
        {after(s)}
        <Meta spawn={s} tick={tick} />
        {node.children.length > 0 && <ul aria-label={`started by ${s.id}`} style={NESTED}>{node.children.map(draw)}</ul>}
      </li>
    );
  };
  if (!tree.length) return null;
  return <>
    <ul aria-label="sub-agent tree" style={{ listStyle: 'none', margin: 0, padding: 0 }}>{shown.map(draw)}</ul>
    {shown.length < tree.length && (
      <button className="tool-btn" onClick={() => setAll(true)}>show {tree.length - shown.length} older</button>
    )}
  </>;
}
const NESTED = { listStyle: 'none', margin: '0 0 0 6px', padding: '0 0 0 10px', borderLeft: '1px solid var(--panel-line)' };
