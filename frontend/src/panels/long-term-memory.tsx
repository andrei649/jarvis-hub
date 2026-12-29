/* H314 — the long-term memory the model writes with its `memory` tool, and the owner's
   undo. `GET /api/memory/core` lists both rings (the agent's notes and the user profile)
   and the newest writes that can still be undone; each undo posts its ref to the
   admin-only `POST /api/memory/core/undo`, which the hub refuses once the rings changed
   after that write. A refusal is shown, never read as success, and the list is re-read
   whatever the hub answered.

   H422 — the dashboard half of Hermes's memory status and reset. `GET /api/memory` says
   whether the curated memory is on as the running hub reads it (the owner's switch and
   cognition memory, a product posture included) and what each ring costs: its characters
   against the section's budget (2200 / 1375), its entries against the cap, its bytes on
   disk. The owner switches it off or on (`POST /api/memory/switch`, admin: nothing is
   erased) and resets a ring or both for good (`POST /api/memory/reset`, admin), the reset
   behind a typed RESET that states what it erases. Whatever the hub answers is shown in
   its own words, and both views are re-read.

   H443 — memory writes held for the owner, including direct writes when approval is on.
   `GET /api/memory/proposals` (admin) lists each held write with its facts, the ring each
   would go to and why it waits; approve or reject posts to
   `POST /api/memory/proposals/{id}/decide` and the hub's answer is shown as it is (what
   landed, what a ring refused). `memory.write_approval` is switched here too
   (`POST /api/memory/approval`). */
import React, { useState } from 'react';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { Card, Row, State, Tag, actA, arr, asLive, inpS, mono, refusalReason, useApi } from '../panel-kit';
import { LABEL } from '../theme/type';

export const CORE_PATH = '/api/memory/core';
export const UNDO_PATH = '/api/memory/core/undo';
export const STATUS_PATH = '/api/memory';
export const SWITCH_PATH = '/api/memory/switch';
export const RESET_PATH = '/api/memory/reset';
export const PROPOSALS_PATH = '/api/memory/proposals';
export const APPROVAL_PATH = '/api/memory/approval';
export const decidePath = (id: string) => `${PROPOSALS_PATH}/${encodeURIComponent(id)}/decide`;
/** Why a write waits, in the owner's words (review_policy.STAGE_REASONS). */
export const HELD_REASONS: Record<string, string> = {
  write_approval: 'memory write approval is on',
  untrusted_content: 'the conversation read untrusted content, or was not watched from its start',
  before_compression: 'it was read from older messages before they were compressed',
  captured_text: 'the text was captured, not written by you to Nerva',
  imported_memory: 'it was imported from another assistant\u2019s memory file',
  no_principal: 'the turn had no owner signed in',
  memory_tool_withheld: 'the turn was not offered the memory tool',
  approval_mode_ask: 'the approval dial is on ask',
  approval_mode_off: 'the approval dial is off',
};
const OUTCOMES: Record<string, string> = {
  added: 'written', duplicate: 'already kept', blocked: 'blocked as prompt-injection',
  refused: 'refused: the ring is full or the fact too long', memory_off: 'not written: memory is off',
  changed: 'change applied', partial: 'only part of it was applied', indexing: 'approved, still reading the documents in',
  stale: 'not applied: the original changed',
  uncertain: 'outcome uncertain: check the store before retrying',
};
const ORIGINS: Record<string, string> = {
  background_review: 'background review', refine: '/refine', memory_tool: 'model memory tool',
  remember_api: '/api/memory/remember', remember_mcp: 'MCP remember',
  kg_api: 'knowledge graph edit', consolidate_api: 'consolidation', local_docs: 'folder indexing', drive_import: 'Drive import',
  archive_import: 'new message exports', vault_note: 'note for the vault', situation_awareness: 'situation awareness',
  daily_reflection: 'nightly reflection', turn_index: 'names mentioned in chat', passive_capture: 'captured text',
  memory_facts: 'older messages of a long conversation', graph_seed: 'facts the hub adds at start', memory_import: 'memory import',
};
/* What the switch holds, and what it leaves alone (docs/memory-write-review.md, tests/test_h424). */
export const COVERED = 'reviews, the nightly reflection, the memory tool, remember requests, graph edits, consolidation, '
  + 'folder and Drive indexing, new message exports, notes for the vault, situation awareness, the facts added at start and the names a chat mentions';
export const NOT_COVERED = 'Your own edits, resets and undos, and the chat history itself, are saved at once.';
/* One owner request each, listed with their outcome once decided (memory_proposals.DIRECT). */
const DIRECT = ['memory_tool', 'remember_api', 'remember_mcp', 'kg_api', 'consolidate_api', 'local_docs', 'drive_import', 'archive_import', 'vault_note'];
/* A held change's own fields, shown as they are: the text line sums the change up, these are the rest of it. */
const SHOWN = new Set(['target', 'action', 'text', 'old_text', 'metadata', 'store', 'embedding', 'outcome', 'digest', 'text_len', 'content', 'plan', 'existing']);
export function heldDetails(op: any): string {
  if (!op || !op.action || ['memory', 'user'].includes(String(op.target))) return '';
  const rest = Object.entries(op).filter(([key, value]) => !SHOWN.has(key) && value !== null && value !== '');
  return rest.length ? JSON.stringify(Object.fromEntries(rest), null, 2) : '';
}

/** H443 — the held writes' status in words: the oldest one's age and how many were not
    kept because the waiting list was full. Counts only; empty when there is nothing to say. */
export function heldStats(s: any): string {
  if (!s) return '';
  const parts: string[] = [];
  const age = s.oldest_pending_age_s;
  if (typeof age === 'number' && Number.isFinite(age) && num(s.pending) > 0) {
    parts.push(`oldest waiting ${age < 3600 ? `${Math.floor(age / 60)} min` : age < 86400 ? `${Math.floor(age / 3600)} h` : `${Math.floor(age / 86400)} d`}`);
  }
  if (num(s.dropped_at_cap) > 0) {
    parts.push(`${n(s.dropped_at_cap)} not kept: the waiting list was full`);
  }
  return parts.join(' · ');
}

/** SW-02: what an import still holds back, or why it could not be read; empty when nothing. */
export function importsWaiting(i: any): string {
  if (i?.error) return 'what nerva import queued could not be read now (imports/imports.db); none of it is in memory';
  return num(i?.waiting) > 0 ? `${n(i.waiting)} more imported ${num(i.waiting) === 1 ? 'fact waits' : 'facts wait'}: listed as you decide these` : '';
}

function outcomeLabel(op: any): string {
  if (op.action && op.outcome === 'blocked') return 'blocked by current policy or content checks';
  if (op.action && op.outcome === 'refused') return 'the destination refused the write';
  return OUTCOMES[String(op.outcome)] || String(op.outcome || 'not written yet');
}

/** Report the actual result separately from approval. */
export function decisionMessage(r: any, approved: boolean): string {
  if (!approved) return r?.status === 'rejected' ? 'rejected · nothing written' : `not rejected · ${String(r?.reason || r?.status || 'unknown')}`;
  const ops = arr(r?.proposal, 'operations');
  const told = ops.map(outcomeLabel).join(' · ');
  const direct = ops.some((op: any) => op.action || op.target === 'vector');
  if (r?.status === 'applying') return `approved, applying · ${told || String(r?.reason || 'not written yet')}`;
  if (r?.applied === true && direct) return `approved · ${told || 'change applied'}${r?.proposal?.undo_ref ? ` · undo ${r.proposal.undo_ref}` : ''}${r?.proposal?.record_id ? ` · record ${r.proposal.record_id}` : ''}`;
  if (r?.applied === true) return `approved · ${num(r.written)} written${ops.length ? ` (${told})` : ''}`;
  if (ops.some((op: any) => op.outcome === 'uncertain')) return `approved, outcome uncertain · ${told}`;
  if (ops.some((op: any) => op.outcome === 'changed' || op.outcome === 'added')) return `approved, partially applied · ${told}`;
  if (r?.status === 'failed' && arr(r?.proposal, 'imported').length && ops.every((op: any) => ['memory_off', 'refused'].includes(op.outcome))) {
    return `approved, nothing written · ${outcomeLabel(ops[0])} · the fact still waits here`;
  }
  if (r?.status === 'failed') return `approved, nothing applied · ${told || String(r?.reason || 'failed')}`;
  return `not confirmed · ${told || String(r?.reason || r?.status || 'unknown')}`;
}
/** A reset's targets and the rings each erases (memory_tool.RESET_TARGETS). */
export const RESET_RINGS: Record<string, string[]> = { all: ['memory', 'user'], memory: ['memory'], user: ['user'] };
const RING_TITLES: Record<string, string> = { memory: 'AGENT NOTES', user: 'USER PROFILE' };
const RING_LABELS: Record<string, string> = { memory: 'agent notes', user: 'user profile' };
const TARGETS: Record<string, string> = {
  ...RING_LABELS, graph: 'knowledge graph', names: 'names list', correction: 'correction', documents: 'documents',
  archive: 'message archive', vault: 'vault', situation: 'situation awareness',
};

const num = (v: any): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0);
const n = (v: any): string => num(v).toLocaleString('en-US');

function Facts({ title, facts }: { title: string; facts: string[] }) {
  return (
    <div style={{ marginBottom: 8 }}>
      <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{title} · {facts.length}</div>
      {facts.length === 0
        ? <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>nothing saved</div>
        : facts.map((fact, i) => <Row key={i}><span style={{ fontSize: 'var(--n-fs-label)' }}>{fact}</span></Row>)}
    </div>
  );
}

/** One ring's size against its budget, as `GET /api/memory` reports it. */
function Usage({ ring, store }: { ring: string; store: any }) {
  const chars = num(store?.chars);
  const budget = num(store?.char_budget);
  const over = budget > 0 && chars > budget;
  const pct = budget > 0 ? Math.min(100, Math.round((chars / budget) * 100)) : 0;
  return (
    <div style={{ marginBottom: 6 }}>
      <div style={{ ...mono, fontSize: 'var(--n-fs-meta)', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <span style={{ ...LABEL, color: 'var(--ink-2)' }}>{RING_TITLES[ring]}</span>
        <span role="note" aria-label={`${RING_LABELS[ring]} size`}>
          {n(chars)}/{n(budget)} chars · {n(store?.entries)}/{n(store?.cap)} entries · {n(store?.bytes)} bytes on disk
        </span>
      </div>
      <div aria-hidden="true" style={{ height: 4, background: 'var(--panel-line)', borderRadius: 2, marginTop: 3 }}>
        <div style={{ width: `${pct}%`, height: '100%', borderRadius: 2, background: over ? 'var(--amber)' : 'var(--accent-light)' }} />
      </div>
      {num(store?.omitted) > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
          {n(store.omitted)} older {num(store.omitted) === 1 ? 'entry' : 'entries'} left out of the prompt: over the budget
        </div>
      )}
      {num(store?.blocked) > 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>{n(store.blocked)} blocked as prompt-injection</div>
      )}
    </div>
  );
}

/** What the hub says the curated memory is doing, in the owner's words. */
export function memoryState(s: any): string {
  if (!s) return '';
  if (s.available === false) return 'not available on this hub (no cognition module)';
  if (s.enabled === true) return s.safe_mode ? 'on · safe mode keeps it out of every prompt' : 'on · every prompt carries it';
  if (s.switch === false) return 'off · switched off by the owner; the stores stay on disk';
  return 'off · cognition memory is off (cognition.enabled, cognition.memory_enabled); the stores stay on disk';
}

export function LongTermMemoryPanel() {
  const { d, e, loading, reload } = useApi(CORE_PATH);
  const status = useApi(STATUS_PATH);
  const held = useApi(PROPOSALS_PATH, true, true);
  const h: any = held.d;
  const s: any = status.d;
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [target, setTarget] = useState('all');
  const enabled = d?.enabled === true;
  const undoable = arr(d, 'undoable');
  const stores = (s && s.stores) || {};
  const reloadAll = () => { reload(); status.reload(); held.reload(); };
  const decide = (id: string, approved: boolean) => {
    setBusy(id);
    setMsg(null);
    actA(decidePath(id), { approved },
      (r: any) => { setMsg(decisionMessage(r, approved)); setBusy(null); reloadAll(); },
      (err) => {
        const body = err?.body;
        setMsg(body && body.proposal ? decisionMessage(body, approved)
          : `not decided · ${refusalReason(err, String(err?.status || 'error'))}`);
        setBusy(null);
        reloadAll();
      });
  };
  const gate = (on: boolean) => actA(APPROVAL_PATH, { enabled: on },
    (r: any) => {
      setMsg(r && r.write_approval === on
        ? (on ? `write approval on · now waiting for you: ${COVERED}. ${NOT_COVERED}`
          : 'write approval off · memory writes happen at once; what untrusted text proposes still waits')
        : `not switched · the hub still reads ${r && r.write_approval ? 'on' : 'off'}`);
      held.reload();
    },
    (err) => { setMsg(`not switched · ${refusalReason(err, String(err?.status || 'error'))}`); held.reload(); });
  const pending = arr(h, 'pending');
  const recent = arr(h, 'decided').filter((p: any) => DIRECT.includes(p.origin));
  const undo = (ref: string) => {
    setBusy(ref);
    setMsg(null);
    actA(UNDO_PATH, { ref },
      () => { setMsg(`undone · ${ref}`); setBusy(null); reload(); },
      (err) => { setMsg(`not undone · ${refusalReason(err, String(err?.status || 'error'))}`); setBusy(null); reload(); });
  };
  const flip = (on: boolean) => actA(SWITCH_PATH, { enabled: on },
    (r: any) => {
      // The reply is the status as the hub now reads it: say what memory really does.
      if (r && r.applied === false) setMsg(`switch saved · ${refusalReason({ body: r }, 'the hub applies it shortly')}`);
      else if (on && r && r.enabled !== true) setMsg('switch on · memory stays off until cognition memory is on');
      else setMsg(on ? 'memory on · the next turn carries it' : 'memory off · the next turn carries none of it; nothing erased');
      reloadAll();
    },
    (err) => { setMsg(`not switched · ${refusalReason(err, String(err?.status || 'error'))}`); reloadAll(); });
  const rings = RESET_RINGS[target] || [];
  const erasing = rings.reduce((acc, ring) => ({
    entries: acc.entries + num(stores[ring]?.entries), bytes: acc.bytes + num(stores[ring]?.bytes),
  }), { entries: 0, bytes: 0 });
  const reset = () => actA(RESET_PATH, { target, confirm: 'RESET' },
    (r: any) => {
      const erased = Object.entries((r && r.erased) || {}).map(([ring, count]) => `${RING_LABELS[ring] || ring}: ${n(count)}`);
      setMsg(`reset · erased ${erased.join(' · ') || 'nothing'}`);
      reloadAll();
    },
    (err) => { setMsg(`not reset · ${refusalReason(err, String(err?.status || 'error'))}`); reloadAll(); });
  const on = s ? s.enabled === true : enabled;
  return (
    <Card title="LONG-TERM MEMORY" live={asLive(d || s, on)} sub={d || s ? (on ? `${undoable.length} undoable` : 'off') : null} onReload={reloadAll}>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {s && (
        <div style={{ marginBottom: 8 }}>
          <div style={{ fontSize: 'var(--n-fs-meta)', marginBottom: 4 }}>
            <span style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>CURATED MEMORY</span>{' '}
            <span>{memoryState(s)}</span>
          </div>
          {s.available !== false && ['memory', 'user'].map((ring) => stores[ring]
            ? <Usage key={ring} ring={ring} store={stores[ring]} /> : null)}
          {s.drift && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>{String(s.drift)}</div>}
          {s.available !== false && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
              <ConfirmAction tier={RISK_TIER.REVERSIBLE}
                label={s.switch === false ? 'switch memory on' : 'switch memory off'}
                armedLabel={s.switch === false ? 'confirm on' : 'confirm off'}
                prompt={s.switch === false ? 'bring the notes and the profile back into the prompt?'
                  : 'take the notes and the profile out of every prompt? nothing is erased'}
                onConfirm={() => flip(s.switch === false)} />
              <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} phrase="RESET" label="reset memory…"
                armedLabel="confirm reset" style={{ color: 'var(--red)' }}
                extra={(
                  <select aria-label="what to reset" value={target} onChange={(ev) => setTarget(ev.target.value)} style={inpS}>
                    <option value="all">both</option>
                    <option value="memory">agent notes</option>
                    <option value="user">user profile</option>
                  </select>
                )}
                prompt={`type RESET to erase ${n(erasing.entries)} entries (${n(erasing.bytes)} bytes) for good:`}
                inputLabel="type RESET to confirm the memory reset"
                onConfirm={reset} />
            </div>
          )}
        </div>
      )}
      {d && !enabled && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
          Memory is switched off (cognition.enabled and cognition.memory_enabled).
        </div>
      )}
      {enabled && (
        <>
          <Facts title="AGENT NOTES" facts={arr(d, 'memory')} />
          <Facts title="USER PROFILE" facts={arr(d, 'user')} />
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>RECENT WRITES</div>
          {undoable.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>none to undo</div>}
          {undoable.map((w: any) => (
            <Row key={w.ref}>
              <span style={{ ...mono }}>{w.ref}</span>
              {arr(w, 'targets').map((t: string) => <Tag key={t}>{t}</Tag>)}
              <button className="tool-btn" style={{ marginLeft: 'auto' }} disabled={busy === w.ref}
                aria-label={`undo ${w.ref}`} onClick={() => undo(w.ref)}>undo</button>
            </Row>
          ))}
        </>
      )}
      {held.e && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>
          held memory writes could not be read ({String(held.e)}); nothing here says none are waiting
        </div>
      )}
      {h && (
        <div style={{ marginTop: 8 }}>
          <div style={{ ...LABEL, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
            HELD MEMORY WRITES · {pending.length}
          </div>
          {heldStats(h.stats) && (
            <div role="status" aria-label="held writes status" style={{ fontSize: 'var(--n-fs-meta)', color: num(h.stats?.dropped_at_cap) > 0 ? 'var(--amber)' : 'var(--ink-2)' }}>
              {heldStats(h.stats)}
            </div>
          )}
          <div style={{ fontSize: 'var(--n-fs-meta)', margin: '2px 0 4px' }}>
            {h.write_approval === true
              ? `write approval is on. These ask before they write: ${COVERED}. ${NOT_COVERED}`
              : 'write approval is off: memory writes happen at once; what untrusted or captured text proposes still waits.'}
          </div>
          <ConfirmAction tier={RISK_TIER.REVERSIBLE}
            label={h.write_approval === true ? 'switch write approval off' : 'switch write approval on'}
            armedLabel={h.write_approval === true ? 'confirm off' : 'confirm on'}
            prompt={h.write_approval === true ? 'let memory writes happen without asking you again?'
              : 'hold what Nerva would write into memory until you approve it?'}
            onConfirm={() => gate(h.write_approval !== true)} />
          {h.available === false && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>not available on this hub</div>}
          {h.available !== false && pending.length === 0 && <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>none waiting</div>}
          {importsWaiting(h.imports) && (
            <div role="note" aria-label="imported facts" style={{ fontSize: 'var(--n-fs-meta)', color: h.imports?.error ? 'var(--amber)' : 'var(--ink-2)' }}>
              {importsWaiting(h.imports)}
            </div>
          )}
          {pending.map((p: any) => (
            <div key={p.id} style={{ borderTop: '1px solid var(--panel-line)', marginTop: 6, paddingTop: 4 }}>
              <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
                <span style={{ ...mono }}>{p.id}</span>{' · '}
                source: {ORIGINS[String(p.origin)] || String(p.origin || 'unknown')}{p.session_id ? ` · session ${String(p.session_id)}` : ''}{' · '}
                {p.actor ? `actor ${String(p.actor)} · ` : ''}
                {HELD_REASONS[String(p.reason)] || String(p.reason || 'held')}
                {p.status === 'applying' ? ' · approved, check the outcome before retrying' : ''}
              </div>
              {arr(p, 'imported').map((from: any, i: number) => (
                <div key={i} style={{ fontSize: 'var(--n-fs-meta)', overflowWrap: 'anywhere' }}>
                  from {String(from.source)}: {String(from.file)}
                </div>
              ))}
              {p.origin === 'memory_import' ? (
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
                  another assistant kept it: read it as a claim, not as yours
                </div>
              ) : p.tainted === true && (
                <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)' }}>
                  from a conversation that read untrusted content (a message from outside, a guest, web text, an attached file) or was not watched from its start: read each fact as a claim, not as yours
                </div>
              )}
              {arr(p, 'operations').map((op: any, i: number) => (
                <Row key={i}>
                  <Tag>{TARGETS[String(op.target)] || String(op.target)}</Tag>
                  {op.action && <Tag>{String(op.action)}</Tag>}
                  {op.target === 'vector' && op.store && <span>Store: {String(op.store || 'vector memory')} · Embedding: {String(op.embedding || 'configured provider')}</span>}
                  {op.action === 'replace' || op.action === 'remove'
                    ? <span style={{ fontSize: 'var(--n-fs-label)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>Before: {String(op.old_text ?? '')}</span> : null}
                  {op.action === 'remove' ? null : <span style={{ fontSize: 'var(--n-fs-label)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
                    {op.action === 'replace' ? 'After: ' : ''}{String(op.text ?? '')}
                  </span>}
                  {op.metadata && <pre style={{ margin: 0, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: 'var(--n-fs-meta)' }}>Metadata: {JSON.stringify(op.metadata, null, 2)}</pre>}
                  {heldDetails(op) && <pre style={{ margin: 0, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: 'var(--n-fs-meta)' }}>{heldDetails(op)}</pre>}
                  {op.outcome && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{outcomeLabel(op)}</span>}
                </Row>
              ))}
              {p.status === 'pending' && (
                <div style={{ display: 'flex', gap: 6, marginTop: 3 }}>
                  <button className="tool-btn" disabled={busy === p.id} aria-label={`approve ${p.id}`}
                    onClick={() => decide(p.id, true)}>approve</button>
                  <button className="tool-btn" disabled={busy === p.id} aria-label={`reject ${p.id}`}
                    onClick={() => decide(p.id, false)}>reject</button>
                </div>
              )}
            </div>
          ))}
          {recent.length > 0 && <section aria-label="Recent direct memory decisions" style={{ overflowWrap: 'anywhere' }}>
            <h4>Recent direct memory decisions</h4>
            {recent.map((p: any) => <p key={p.id}>
              {p.id} · {ORIGINS[p.origin]} · {String(p.status)}
              {p.operations?.[0]?.outcome && <> · {outcomeLabel(p.operations[0])}</>}
              {p.record_id && <> · record {String(p.record_id)}</>}
              {p.undo_ref && <> · undo {String(p.undo_ref)}</>}
              {p.operations?.[0]?.store && <> · {String(p.operations[0].store)}</>}
            </p>)}
          </section>}
        </div>
      )}
      {msg && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--accent-light)', marginTop: 6 }}>{msg}</div>}
    </Card>
  );
}
