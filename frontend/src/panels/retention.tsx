/* H262 — retention asks a person before it deletes deeper.

   A settings write that would make retention delete more than the last approved setting
   is not written: the hub sends its retention keys to the approval queue as an
   irreversible (tier 3) task and answers 202 with the task id and the gated keys. The
   Settings panel says so ("sent to Approvals"), never "saved".

   - RetentionBanner sits in the Retention category. Retention switched on with nothing
     approved yet deletes nothing (the sweep clamps to the approved snapshot, and there is
     none), so the banner says that and offers Confirm: the stored retention values sent
     again, which queues them for a person to accept (GET /api/admin/retention says
     whether one is awaited). A card already waiting (`pending_task`) replaces Confirm with
     a pointer to Approvals, so a reload never queues a second one.
   - RetentionCard is the Decision Inbox's view of such a task: the horizons before and
     after, the kinds of data it deepens, and what it would delete per kind — a count that
     reached the hub's limit is a lower bound ("500+"), a kind the hub cannot count says so.
     Every archived chat past the new horizon counts, however recently it was archived: the
     sweeps of the next 7 days (the grace) delete them all.
   - saveOrder sends the ungated one of `retention` / `memory` first in a Settings save. */
import React, { useEffect, useState } from 'react';
import { apiPut } from '../api/client';
import { note, listedReasons, localModelRefusal, refusalReason, useApi } from '../panel-kit';
import { inTwo, useRomanian } from '../page-lang';

export const RETENTION_STATE_PATH = '/api/admin/retention';
export const RETENTION_SETTINGS_PATH = '/api/admin/settings/retention';
/** The approval-queue kind a deeper retention write becomes (agents/core/retention.py). */
export const RETENTION_KIND = 'settings.retention';

/** The retention category's own retention keys as the hub stores them (`current` of the
    state route, `{"retention.enabled": true, …}`), as a PUT body's values. */
export function retentionConfirmValues(current: any): Record<string, any> {
  const out: Record<string, any> = {};
  if (!current || typeof current !== 'object') return out;
  for (const [name, value] of Object.entries(current)) {
    if (name.startsWith('retention.')) out[name.slice('retention.'.length)] = value;
  }
  return out;
}

/** The order a save sends its dirty categories in (review round 2, then its verify). The
    hub judges each write against what is stored, never a waiting card, so the write that
    goes to Approvals must come after the one it depends on:
    - retention already on: `retention` first. A memory write (archiving on) is the gated
      one, and its card previews the retention settings just written.
    - retention off: `memory` first. Turning archiving on is not gated then, so it is
      written, and the retention write's card previews the archiving it will run with.
    Either way an accept applies instead of being refused as changed since the request. */
export function saveOrder(cats: string[], retentionOn: boolean): string[] {
  const first = retentionOn ? 'retention' : 'memory';
  const second = retentionOn ? 'memory' : 'retention';
  const rank = (c: string) => (c === first ? 0 : c === second ? 1 : 2);
  return cats.map((c, i) => [c, i] as [string, number])
    .sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([c]) => c);
}

/** "sent to Approvals · a, b · task 42": what a 202 queued, and where to decide it. */
export function approvalNote(r: any): string {
  const gated = Array.isArray(r?.gated) ? r.gated.map(String) : [];
  return `sent to Approvals · ${gated.join(', ') || 'retention settings'}${r?.pending != null ? ` · task ${r.pending}` : ''}`
    + ' — a person accepts it in the Decision Inbox';
}

/** The Settings status lines for one saved category: its Approvals note when the hub
    queued it (202 with `pending`), none for a plain write. */
export function sentFor(cat: string, r: any): string[] {
  return r && r.pending != null ? [`${cat}: ${approvalNote(r)}`] : [];
}

/** A refusal as a person reads it: what the hub lists as wrong, one sentence for each value; else the
    body's `reason` (why the queue could not take it, what a refused undo needs), then its `error`,
    then the generic fallback. */
export function refusedWhy(err: any, fallback = 'refused'): string {
  const unsafe = localModelRefusal(err) || listedReasons(err);
  if (unsafe) return unsafe;
  for (const key of ['reason', 'error']) {
    const v = err?.body?.[key];
    if (typeof v === 'string' && v.trim()) return v.trim();
  }
  return refusalReason(err, fallback);
}

export function RetentionBanner({ refresh = 0 }: { refresh?: number }) {
  const { d, reload } = useApi(RETENTION_STATE_PATH, true, true);
  const [sent, setSent] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (refresh) reload(); }, [refresh]); // eslint-disable-line
  if (!d || (d as any).awaiting_approval !== true) return null;
  const waiting = (d as any).pending_task;
  const confirm = () => {
    setBusy(true); setError('');
    apiPut(RETENTION_SETTINGS_PATH, { values: retentionConfirmValues((d as any).current) }, { admin: true })
      .then((r: any) => { if (r?.pending != null) setSent(approvalNote(r)); else reload(); })
      .catch((err) => setError(`not sent · ${refusedWhy(err)}`))
      .finally(() => setBusy(false));
  };
  return <div data-testid="retention-unconfirmed" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', margin: '2px 0 6px',
    padding: '5px 7px', border: '1px solid var(--amber)', borderRadius: 4 }}>
    <div><span style={{ color: 'var(--amber)' }}>Retention is on but not confirmed</span>: it deletes nothing until a
      person approves these settings once. Confirming sends them to Approvals.</div>
    {!sent && waiting != null
      ? <div data-testid="retention-confirm-waiting" role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>
          waiting in Approvals · task {String(waiting)} — a person accepts it in the Decision Inbox</div>
      : sent
      ? <div data-testid="retention-confirm-sent" role="status" style={{ ...note, fontSize: 'var(--n-fs-meta)', marginTop: 4 }}>{sent}</div>
      : <button className="tool-btn" style={{ marginTop: 4 }} disabled={busy} aria-label="confirm retention settings"
          onClick={confirm}>{busy ? 'sending…' : 'confirm'}</button>}
    {error && <div data-testid="retention-confirm-refused" role="alert" style={{ ...note, fontSize: 'var(--n-fs-meta)', color: 'var(--red)', marginTop: 4 }}>{error}</div>}
  </div>;
}

const days = (n: any, ro: boolean) => (typeof n === 'number' ? `${n} ${ro ? (n === 1 ? 'zi' : n >= 20 ? 'de zile' : 'zile') : 'days'}` : ro ? 'se păstrează mereu' : 'kept forever');
/** One would-delete count: `{count, more}` (more: the hub stopped at its limit, so "N+"),
    `{counted: false}` (the hub cannot count this kind), or an older card's plain number. */
const count = (n: any, one: string, many: string) => {
  if (n && typeof n === 'object') {
    if (n.counted === false) return `${many}: not counted`;
    if (typeof n.count === 'number') return `${n.count}${n.more ? '+' : ''} ${n.count === 1 && !n.more ? one : many}`;
    return `${many}: unknown`;
  }
  return typeof n === 'number' ? `${n} ${n === 1 ? one : many}` : `${many}: unknown`;
};

/** The Decision Inbox card of a `settings.retention` task, from the preview it carries. */
export function RetentionCard({ task }: { task: any }) {
  const ro = useRomanian();
  const t = inTwo(ro);
  const preview = task?.payload?.preview;
  if (!preview || typeof preview !== 'object') return null;
  const after = preview.horizons && typeof preview.horizons === 'object' ? preview.horizons : {};
  const approved = preview.approved && typeof preview.approved === 'object' ? preview.approved : null;
  const widened: string[] = Array.isArray(preview.widened) ? preview.widened.map(String) : [];
  const gone = preview.would_delete || {};
  return <div data-testid="retention-card" style={{ margin: '3px 0 7px 12px', fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' }}>
    {!approved && <div style={{ color: 'var(--amber)' }}>{t('nothing approved yet: retention deletes nothing until this is accepted', 'încă nu s-a aprobat nimic: nu se șterge nimic până nu accepți')}</div>}
    {/* "audit: kept forever → 30 days": a data class and its horizons in words, not identifiers. */}
    {Object.keys(after).map((name) => <div key={name} style={note}>
      {name}: {days(approved ? approved[name] : null, ro)} → {days(after[name], ro)}
      {widened.includes(name) && <span style={{ color: 'var(--red)' }}> · {t('deeper', 'șterge mai mult')}</span>}
    </div>)}
    <div style={{ marginTop: 2 }}>{t('would delete:', 'ar șterge:')} {count(gone.archived_chats, t('archived chat', 'conversație arhivată'), t('archived chats', 'conversații arhivate'))} {t('past the horizon now (gone within 7 days)', 'trecute deja de termen (dispar în 7 zile)')}
      {gone.chats_to_archive !== undefined && <>{' · '}{count(gone.chats_to_archive, t('chat', 'conversație'), t('chats', 'conversații'))} {t('archived by the next sweep, deleted 7 days later', 'arhivate la următoarea trecere, șterse 7 zile mai târziu')}</>}
      {' · '}{count(gone.audit_rows, t('audit row', 'rând de audit'), t('audit rows', 'rânduri de audit'))}
      {gone.ingestion !== undefined && <>{' · '}{count(gone.ingestion, t('ingestion root', 'sursă importată'), t('ingestion', 'surse importate'))}</>}
      {gone.attachments !== undefined && <>{' · '}{count(gone.attachments, t('attachment', 'atașament'), t('attachments', 'atașamente'))}</>}</div>
    <div style={{ color: 'var(--red)', marginTop: 2 }}>{t('accepting lets the sweep delete this data; what it deletes cannot be undone', 'dacă accepți, aceste date vor fi șterse; ce se șterge nu mai poate fi recuperat')}</div>
  </div>;
}
