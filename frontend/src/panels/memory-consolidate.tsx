/* CONSOLIDATE — the sixth memory-hygiene leg (DRA-27), the one deliberately left unwired
   until two questions were answered in the backend. Three routes, all called here:

     · GET  /api/memory/consolidate/preview   the `existing` memories a plan runs against
     · POST /api/memory/consolidate           the reversible plan (ADD/UPDATE/DELETE/NOOP)
     · POST /api/memory/consolidate/apply     apply — or dry-run — that plan (SQLite writes need admin)

   (1) WHERE `existing` COMES FROM. The planner takes {candidates, existing} and a plan against
       `existing: []` is degenerate by construction: every candidate reads as "novel" and the
       card would be a fake. The preview route is fused recall over the LIVE store adapted to
       the planner's {id, key, text} shape, scanned like every recall (an injection-flagged
       memory arrives redacted, tagged) and taint-scoped like one. This panel never fabricates
       an `existing` list and never sends an empty one: the plan and apply buttons are
       withheld until the preview returned rows, and the reason is written on the card.
   (2) WHERE APPLY LIVES. The apply route refuses `existing: []` (422 `existing_required`),
       an unknown op, a target not in `existing`, an ADD/UPDATE with no text — each with a
       stable `reason` the card prints verbatim. A dry run touches nothing and says
       `persistence: dry_run`; a real apply merges the snapshot and writes ADD/UPDATE/DELETE
       to the vector store, reporting `persisted` counts AND `skipped` rows with their reason
       (`not_vector_backed` for graph-only memories, `no_embedding` when nothing could be
       embedded). "counts" is what the plan did to the snapshot; "persisted" is what really
       landed. They differ, and the card shows both rather than the flattering one.

   Honesty contract: `available:false` is rendered as the reason the backend gave, under an
   amber chip; a `tainted:true` preview says the recall touched untrusted or flagged memory
   (that is what escalates a later action to the approval queue, SEC-B5); every mutation
   passes onErr so a refusal is never a silent success (panel-kit.tsx:93-97). */
import React, { useState } from 'react';
import { useApi, arr, mono, asLive, Card, State, Row, Tag, act, actA, inpS, taS } from '../panel-kit';
import { apiPost } from '../api/client';
import { ConfirmAction, RISK_TIER } from '../confirm';
import { showDate } from '../clock';

const OP_COLOUR = {
  ADD: 'var(--green)',
  UPDATE: 'var(--accent-light)',
  DELETE: 'var(--red)',
  NOOP: 'var(--ink-2)',
};

/* One candidate per line; an optional `key: text` prefix becomes the planner's `key`. */
export function parseCandidates(raw: string): { key?: string; text: string }[] {
  return String(raw || '')
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)
    .map((l) => {
      const m = /^([A-Za-z0-9_.-]{1,40}):\s+(.+)$/.exec(l);
      return m ? { key: m[1], text: m[2] } : { text: l };
    });
}

const refusalText = (err: any, verb: string) => {
  const reason = err && err.body && (err.body.reason || err.body.error);
  return `${verb} refused (${String((err && err.status) || '?')})${reason ? ` · ${String(reason)}` : ''}`;
};

/* H488 — with memory write approval on, apply answers 202: nothing changed, the owner decides first. */
const heldNotice = (what: string, r: any) =>
  `${what} waiting for your approval in Long-Term Memory · ${String(r?.proposal_id || '')} · nothing written yet`;

const day = (seconds: number) => showDate(seconds * 1000);

export function MemoryConsolidatePanel() {
  const [draft, setDraft] = useState('');
  const [query, setQuery] = useState('');
  const path = '/api/memory/consolidate/preview?q=' + encodeURIComponent(query) + '&top_k=20';
  const { d, e, loading, reload } = useApi(path);
  const raw: any = d;
  const previewError = e || raw?.error;
  const existing = previewError ? [] : arr(d, 'existing');
  const available = !!(d && d.available && !previewError);
  // The hub names the store when it keeps memory after a restart; only the owner changes that one.
  const kept = !!raw?.vector_backend;

  const [cands, setCands] = useState('');
  const [plan, setPlan] = useState(null);
  const [summary, setSummary] = useState(null);
  const [result, setResult] = useState(null);
  const [err, setErr] = useState(null);
  const [active, setActive] = useState(null);
  const [notice, setNotice] = useState(null);

  const candidates = parseCandidates(cands);
  const canPlan = !active && available && existing.length > 0 && candidates.length > 0;
  const canApply = !active && !!plan && Array.isArray(plan) && plan.length > 0 && existing.length > 0;

  const search = () => {
    if (active || plan) { setErr('Cancel the current edit or delete, or discard the plan before changing the recall query.'); return; }
    setErr(null); setResult(null); setNotice(null); setPlan(null); setSummary(null);
    if (draft === query) reload(); else setQuery(draft);
  };

  const makePlan = () => {
    setErr(null); setResult(null);
    act('/api/memory/consolidate', { candidates, existing },
      (r: any) => { setPlan(arr(r, 'plan')); setSummary(r && r.summary ? r.summary : null); },
      (ex) => { setPlan(null); setSummary(null); setErr(refusalText(ex, 'plan')); });
  };

  const apply = (dryRun: boolean) => {
    setErr(null); setResult(null);
    const request = !dryRun && kept ? actA : act;
    request('/api/memory/consolidate/apply', { plan, existing, dry_run: dryRun },
      (r: any) => {
        if (r?.pending === true) {
          setPlan(null); setSummary(null); setNotice(heldNotice('plan', r));
          return;
        }
        setResult(r);
        if (!dryRun && r?.ok && !arr(r, 'skipped').length && !arr(r, 'errors').length) {
          setPlan(null); setSummary(null); reload();
        }
      },
      (ex) => setErr(refusalText(ex, dryRun ? 'dry run' : 'apply')));
  };

  const applyRow = async () => {
    if (!active) return false;
    const { row, op, text } = active;
    setErr(null);
    setActive({ ...active, busy: true });
    try {
      const step = op === 'UPDATE' ? { op, target_id: row.id, text } : { op, target_id: row.id };
      const r: any = await apiPost('/api/memory/consolidate/apply',
        { plan: [step], existing: [row], dry_run: false }, { admin: true });
      if (r?.pending === true) {
        setActive(null); setPlan(null); setSummary(null); setResult(null);
        setNotice(heldNotice(op === 'UPDATE' ? 'edit' : 'delete', r));
        return true;
      }
      if (r?.ok !== true || Number(r?.persisted?.[op]) !== 1 || arr(r, 'skipped').length || arr(r, 'errors').length) {
        const reasons = [...arr(r, 'skipped'), ...arr(r, 'errors')].map((s) => s.reason === 'deleted_later'
          ? 'the service does not answer. No search finds this record any more, and the service deletes it when it answers' : s.reason || 'unknown');
        setErr(`${op.toLowerCase()} not persisted · ${reasons.join(', ') || 'store did not confirm the change'}`);
        setActive({ ...active, busy: false });
        return false;
      }
      setActive(null); setPlan(null); setSummary(null); setResult(null);
      setNotice(`${op === 'UPDATE' ? 'edit' : 'delete'} persisted · refreshed recall results`);
      reload();
      return true;
    } catch (ex) {
      setErr(refusalText(ex, op.toLowerCase()));
      setActive({ ...active, busy: false });
      return false;
    }
  };

  const counts = (c: any) => (c ? ['ADD', 'UPDATE', 'DELETE', 'NOOP'].map((k) => `${k} ${Number(c[k] || 0)}`).join(' · ') : '');

  return (
    <Card title="CONSOLIDATE" live={asLive(previewError ? null : d, available)}
      sub={previewError ? 'preview failed' : d ? (available ? `${existing.length} existing` : 'unavailable') : null}
      onReload={() => { if (active || plan) setErr('Cancel the current edit or delete, or discard the plan before refreshing.'); else reload(); }}>
      <State e={null} loading={loading && !previewError} n={d || previewError ? 1 : 0} />
      {previewError && <div role="alert" style={{ color: 'var(--red)', marginTop: 6 }}>
        preview failed · {String(previewError)}
      </div>}

      {d && !available && !previewError && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>
          {'no memory manager' + (raw.reason ? ` · ${String(raw.reason)}` : '')} — no existing memories to plan against
        </div>
      )}

      <div style={{ display: 'flex', gap: 6, marginTop: 8, alignItems: 'center' }}>
        <input value={draft} placeholder="recall query for existing memories" aria-label="recall query"
          onChange={(ev) => setDraft(ev.target.value)}
          onKeyDown={(ev) => { if (ev.key === 'Enter') search(); }}
          style={{ ...inpS, flex: 1 }} />
        <button className="tool-btn" onClick={search}>recall</button>
      </div>
      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        Blank query shows up to 20 recent entries without contacting the embedding model. Search terms are sent in the URL and may be embedded; use neutral search terms.
      </div>

      {d && available && existing.length === 0 && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>
          nothing recalled — a plan against no existing memories is degenerate (every candidate reads as novel), so plan and apply are withheld
        </div>
      )}
      {d && available && raw.tainted && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>
          recall touched untrusted or injection-flagged memory · an action born of it queues for approval
        </div>
      )}

      {existing.map((m, i) => {
        const editable = kept && m.persistable === true
          && typeof m.id === 'string' && /^[a-f0-9]{64}$/i.test(m.vector_revision || '');
        return <React.Fragment key={m.id ?? i}><Row>
          <span style={{ ...mono, color: 'var(--ink-2)', minWidth: 60, overflow: 'hidden', textOverflow: 'ellipsis' }}>{m.key || m.id}</span>
          <span style={{ color: m.injection_flagged ? 'var(--amber)' : 'var(--ink)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{m.text}</span>
          <Tag>{m.source || 'memory'}</Tag>
          {(m.origin || m.created_at) && <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', maxWidth: '40%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {[m.origin && `from ${m.origin}`, m.created_at && `saved ${day(m.created_at)}`,
              m.corrected_at && `corrected ${day(m.corrected_at)}`].filter(Boolean).join(' · ')}
          </span>}
          {!m.persistable && <Tag c="var(--amber)">graph-only</Tag>}
          {m.tainted && <Tag c="var(--amber)">tainted</Tag>}
          {editable && !m.injection_flagged && <button className="tool-btn" aria-label={`edit ${m.id}`}
            disabled={!!active || !!plan}
            onClick={() => { setErr(null); setActive({ row: m, op: 'UPDATE', text: m.text }); }}>edit</button>}
          {editable && <button className="tool-btn" aria-label={`delete ${m.id}`}
            disabled={!!active || !!plan}
            onClick={() => { setErr(null); setActive({ row: m, op: 'DELETE' }); }}>delete</button>}
        </Row>
        {active?.row === m && <div style={{ margin: '6px 0 10px', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          <div>{m.text}</div>
          {active.op === 'UPDATE' && <textarea aria-label="replacement text" value={active.text}
            onChange={(ev) => setActive({ ...active, text: ev.target.value })} style={taS} />}
          <div style={{ marginTop: 6 }}>
            {active.op === 'UPDATE'
              ? <ConfirmAction tier={RISK_TIER.REVERSIBLE} label={`save edit ${m.id}`}
                  disabled={!active.text?.trim() || active.text === m.text}
                  prompt="Replace only this search memory. Other memories stay as they are."
                  onConfirm={applyRow} />
              : <ConfirmAction tier={RISK_TIER.IRREVERSIBLE_OR_MONEY} label={`delete ${m.id}`} open
                  armedLabel={`confirm delete ${m.id}`} phrase="DELETE" repeatConfirms={false}
                  prompt="This permanently deletes this search memory. The original text cannot be recovered here."
                  onConfirm={applyRow} />}
            <button className="tool-btn" disabled={!!active.busy}
              onClick={() => { setActive(null); setErr(null); }}>cancel</button>
          </div>
        </div>}
        </React.Fragment>;
      })}

      <div style={{ marginTop: 8 }}>
        <textarea value={cands} placeholder={'candidate memories, one per line · optional "key: text"'}
          aria-label="candidate memories"
          onChange={(ev) => setCands(ev.target.value)} style={taS} />
      </div>
      <div style={{ display: 'flex', gap: 6, marginTop: 6, alignItems: 'center' }}>
        <button className="tool-btn" disabled={!canPlan} onClick={makePlan}>plan</button>
        <button className="tool-btn" disabled={!canApply} onClick={() => apply(true)}>dry run</button>
        <button className="tool-btn" disabled={!canApply} onClick={() => apply(false)}>apply</button>
        {plan && <button className="tool-btn" onClick={() => { setPlan(null); setSummary(null); setResult(null); setErr(null); }}>discard plan</button>}
        {summary && <span style={{ ...mono, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{counts(summary)}</span>}
      </div>

      {Array.isArray(plan) && plan.map((op, i) => (
        <Row key={i}>
          <Tag c={OP_COLOUR[op.op] || 'var(--ink-2)'}>{op.op}</Tag>
          <span style={{ color: 'var(--ink)', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {op.text || (op.target_id ? `→ ${op.target_id}` : '')}
          </span>
          <span style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>{op.reason || ''}</span>
        </Row>
      ))}

      {result && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }} data-testid="apply-result">
          <div style={{ color: result.dry_run ? 'var(--amber)' : 'var(--green)' }}>
            {result.dry_run ? 'dry run · nothing written' : arr(result, 'skipped').length || arr(result, 'errors').length ? 'partial apply' : 'applied'} · snapshot {counts(result.counts)}
          </div>
          {!result.dry_run && (
            <div>
              {'persisted ' + ['ADD', 'UPDATE', 'DELETE'].map((k) => `${k} ${Number((result.persisted || {})[k] || 0)}`).join(' · ')}
              {' · '}{String(result.persistence || '')}
            </div>
          )}
          {arr(result, 'skipped').map((s, i) => (
            <div key={i} style={{ color: 'var(--amber)' }}>{`skipped ${s.op || ''} #${s.index ?? '?'} · ${s.reason || 'unknown'}`}</div>
          ))}
          {arr(result, 'errors').map((s, i) => (
            <div key={i} style={{ color: 'var(--red)' }}>{`error ${s.op || ''} #${s.index ?? '?'} · ${s.reason || 'unknown'}`}</div>
          ))}
        </div>
      )}

      {err && <div role="alert" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 6 }}>{err}</div>}
      {notice && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>{notice}</div>}

      <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
        Mem0-style plan over what the store really holds: a dry run never writes; apply merges the snapshot and persists vector-backed rows only — graph-only rows are skipped and named.
      </div>
    </Card>
  );
}
