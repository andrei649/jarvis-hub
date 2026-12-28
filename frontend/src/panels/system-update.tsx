/* Restart / update — restart Nerva and check whether it is behind (G21 · H160/H173).

   The hub reads its own checkout (agents/core/hub_update.py): version, branch, commit,
   whether the tree has uncommitted changes, and how far behind its upstream it is as of the
   last fetch, with the fetch's age. "Check now" fetches the upstream and shows the log as
   it runs. With update trust pinned (H624) it plans and requests an update to the default
   target (the pinned commit, else the branch updates come from, which the owner can choose: H173) or to a tag or commit the owner types, showing
   the target's signature status; otherwise the hub says why, and the steps are in
   docs/UPGRADE.md. A copy that is no git checkout updates another way: the panel then shows
   the commands for how it was installed (H623). "Restart" asks the hub to restart itself; where the owner's approval mode
   asks first it becomes an approval card, and a hub that was not started by serve.py says it
   cannot. The log of whatever runs is the hub's own, live, and goes on after a restart
   (ops-action-log.tsx). */
import React, { useEffect, useRef, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
// The panel keeps its last answer in a `note` state, so the kit's note style is noteS here.
import { Card, Tag, mono, note as noteS, refusalReason, useApi } from '../panel-kit';
import { OpsLogView, useOpsAction } from './ops-action-log';
import { UninstallPanel } from './uninstall';
import { showDateTime } from '../clock';

export const OPS_UPDATE_PATH = '/api/admin/ops/update';

/** How this copy was installed, and the commands that fit it (H623, agents/core/install_method.py). */
type Install = { method: string; evidence: string; root: string; scope: 'user' | 'system' | 'container'; update: string[]; repair: string[];
  before_update: string[]; data_at_risk: string[]; note: string; services: { name: string }[] };
type Check = { version: string; install: string; install_method?: Install; restart: 'self' | 'manual'; branch: string | null; commit: string | null;
  upstream: string | null; behind: number | null; ahead: number | null; fetched_seconds_ago: number | null;
  dirty: boolean | null; can_apply: boolean; apply_refused: string[]; manual_steps: string };
type Action = { id: string; kind: string; status: 'running' | 'ok' | 'failed' };
type Start = { pid: number; start: string; started_at: number | null; commit: string | null };
type Restart = { requested_at: number | null; by: string | null; manager?: string | null; before: Start | null; after?: Start | null;
  new_process?: boolean | null; ready_at: number | null };
type Lock = { held: boolean; says: string | null };
type Receipt = { id: string; kind: string; from: string | null; to: string | null; from_version?: string | null; to_version?: string | null;
  phase?: string; result?: string | null; reason?: string | null; rollback_reason?: string | null; action_id?: string | null;
  data_restore_staged?: boolean; data_restored?: boolean; stash_restored?: boolean; action_needed?: string | null; interrupted_at?: string | null; log?: string[];
  detail?: string | null; restart_evidence?: Restart | null };
type Trust = { configured: boolean; mode: string | null; fingerprints?: string[]; commit?: string };
type Plan = { can_apply: boolean; refused: string[]; from: string | null; to: string | null; from_version: string | null;
  to_version: string | null; commit_count: number; commit_count_exact?: boolean; hud_bundle_changed?: boolean; frontend_changed?: boolean; file_count: number; migrations: string[]; migrations_uncertain?: boolean;
  dependencies: { changed: boolean; command: string | null; refused?: string | null };
  commits: { sha: string; subject?: string }[]; verdict?: { trusted: boolean; how?: string; signer?: string; reason?: string } | null };
type Target = { ref: string | null; commit: string | null; signature: string; signer?: string | null; reason?: string | null };
type UpdateCheck = Check & { trust?: Trust; target?: Target; in_progress?: Receipt | null; last_receipt?: Receipt | null; lock?: Lock;
  follows?: { source: 'owner' | 'checkout'; label: string | null; set_at?: number | null } | null; newer?: boolean | null; shallow?: boolean | null };
/** The step an update was at when Nerva or the computer stopped in the middle of it. */
const cutOff = (r: Receipt) => (r.interrupted_at ? ` · cut off while ${r.interrupted_at}` : '');
const at = (seconds: number | null | undefined) => (seconds == null ? 'at an unknown time' : showDateTime(seconds * 1000));
const started = (s: Start | null) => (s ? `process ${s.pid} (start ${s.start})` : 'an unknown process');
/** What the receipt says about the restart: who asked, and which process answered (H013). */
export function restartWords(r: Restart): string {
  const asked = r.by === 'nerva' ? `asked for ${at(r.requested_at)} by ${started(r.before)}${r.manager ? ` under ${r.manager}` : ''}` : r.by === 'owner' ? `left to you ${at(r.requested_at)}` : 'who asked for it is not on record';
  if (!r.after) return `${asked}; no new process has answered yet`;
  const same = r.new_process === false ? ', which is the same start: Nerva did not restart' : '';
  return `${asked}; ${started(r.after)} started ${at(r.after.started_at)} from ${short(r.after.commit)}${same}${r.ready_at ? `, ready ${at(r.ready_at)}` : ''}`;
}
const METHODS: Record<string, string> = { git: 'git checkout', archive: 'unpacked release archive', container: 'container', packaged: 'packaged app',
  homebrew: 'Homebrew', winget: 'winget', unknown: 'not known' };
function Steps({ title, steps }: { title: string; steps: string[] }) {
  if (!steps.length) return null;
  return (<>
    <div style={{ marginTop: 4 }}>{title}</div>
    <ol aria-label={title} style={{ margin: 0, paddingInlineStart: 20 }}>{steps.map((s) => <li key={s} style={{ ...mono, overflowWrap: 'anywhere' }}>{s}</li>)}</ol>
  </>);
}
/** What updates and repairs a copy that Nerva cannot move forward itself. */
function OtherWay({ how }: { how: Install }) {
  return (
    <div role="region" aria-label="how to update this copy" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
      {how.data_at_risk.length > 0 && <div style={{ color: 'var(--amber)' }}>An update by {METHODS[how.method]} deletes this folder, with your data in it: {how.data_at_risk.join(', ')}</div>}
      <Steps title="First take your data out" steps={how.before_update} />
      <Steps title="To update" steps={how.update} />
      <Steps title="To repair" steps={how.repair} />
      {how.note && <div style={noteS}>{how.note}</div>}
    </div>
  );
}
const short = (sha: string | null | undefined) => (sha ? sha.slice(0, 12) : '—');

/** A count the hub could not know is said to be unknown, with what is known about it. */
function behindWords(c: UpdateCheck): string {
  if (c.behind != null) return `${c.behind} commit(s)`;
  if (c.newer) return `behind by an unknown number${c.shallow ? ' (this clone does not hold the whole history)' : ''}`;
  return 'unknown';
}

export function ago(s: number | null | undefined): string {
  if (s == null) return 'fetch time unknown';
  if (s < 90) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

const why = (err: any) => {
  const body = err?.body;
  if (body && typeof body === 'object' && typeof body.detail === 'string') return body.detail;
  return refusalReason(err, String(err?.status || 'error'));
};

export function SystemUpdatePanel({ retryMs }: { retryMs?: number }) {
  const { d, e, reload } = useApi(OPS_UPDATE_PATH, true, true);
  const c = d as UpdateCheck | null;
  const [plan, setPlan] = useState<Plan | null>(null);
  const [sending, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [ref, setRef] = useState('');
  const [channel, setChannel] = useState('');
  const [receiptsOpen, setReceiptsOpen] = useState(false);
  const [receiptRows, setReceiptRows] = useState<Receipt[] | null>(null);
  const [receiptsErr, setReceiptsErr] = useState<string | null>(null);
  const live = useOpsAction(retryMs, !!c);      // once the owner's own read answered
  const running = live.action?.status === 'running' && live.link !== 'refused';
  const busy = sending || (running && !live.action?.reporting);   // a report holds nothing back
  const ran = useRef(false);
  useEffect(() => {                             // what it did changes the facts above the log
    if (ran.current && !running) reload();
    ran.current = running;
  }, [running]);

  const loadReceipts = () => {
    setBusy(true);
    setReceiptsErr(null);
    apiGet<{ receipts?: Receipt[] }>('/api/admin/ops/update/receipts', { admin: true })
      .then((res) => {
        setReceiptRows(Array.isArray(res?.receipts) ? res.receipts : []);
        setBusy(false);
      })
      .catch((x: any) => {
        setReceiptRows(null);
        setReceiptsErr(`no receipts · ${why(x)}`);
        setBusy(false);
      });
  };
  const toggleReceipts = () => {
    if (receiptsOpen) {
      setReceiptsOpen(false);
      return;
    }
    setReceiptsOpen(true);
    loadReceipts();
  };

  const fetchNow = () => {
    setBusy(true); setNote(null);
    apiPost<Action>('/api/admin/ops/update/fetch', {}, { admin: true })
      .then(() => setBusy(false))
      .catch((x: any) => { setBusy(false); setNote(`not checked · ${why(x)}`); });
  };
  const restart = () => {
    setConfirming(false); setBusy(true); setNote(null);
    apiPost<Action | { status: 'pending_approval'; task_id: number }>('/api/admin/ops/restart', { confirm: 'restart' }, { admin: true })
      .then((a) => {
        setBusy(false);
        if ('task_id' in a) setNote(`approval card #${a.task_id} queued: your approval mode asks before Nerva restarts — accept it in the approval queue`);
      })
      .catch((x: any) => { setBusy(false); setNote(`not restarted · ${why(x)}`); });
  };

  const showPlan = () => {
    setBusy(true); setNote(null);
    const wanted = ref.trim();
    apiGet<Plan>(`/api/admin/ops/update/plan${wanted ? `?ref=${encodeURIComponent(wanted)}` : ''}`, { admin: true })
      .then((p) => { setPlan(p); setBusy(false); })
      .catch((x: any) => { setBusy(false); setNote(`no plan · ${why(x)}`); });
  };
  const queueCard = (path: string, body: object, what: string) => {
    setBusy(true); setNote(null);
    apiPost<{ task_id: number }>(path, body, { admin: true })
      .then((r) => { setBusy(false); setNote(`approval card #${r.task_id} queued: ${what} — accept it in the approval queue`); reload(); })
      .catch((x: any) => { setBusy(false); setNote(`not queued · ${why(x)}`); });
  };
  const askChannel = () => {
    const name = channel.trim();
    const cut = name.indexOf('/');
    if (cut < 1 || cut === name.length - 1) { setNote('not queued · write it as remote/branch, such as origin/main'); return; }
    queueCard('/api/admin/ops/update/channel', { remote: name.slice(0, cut), branch: name.slice(cut + 1) }, `take updates from ${name}`);
  };
  const flight = c?.in_progress || null;
  const last = c?.last_receipt || null;
  const how = c?.install_method;

  return (<>
    <Card title="RESTART / UPDATE" live={c ? 'live' : undefined} onReload={reload}
      sub={c ? `v${c.version}${c.commit ? ` · ${c.commit}` : ''}` : null}>
      {e && <div role="status" style={{ color: 'var(--amber)', fontSize: 'var(--n-fs-meta)' }}>not loaded · {String(e)}</div>}
      {c && (
        <dl style={{ margin: 0, fontSize: 'var(--n-fs-meta)', display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '2px 8px' }}>
          <dt>Install</dt><dd style={{ margin: 0 }}>{how ? `${METHODS[how.method] || how.method} · ${how.root}` : c.install}{how?.services.length ? ` · started by ${how.services.map((s) => s.name).join(', ')}` : ''}</dd>
          <dt>Branch</dt><dd style={{ margin: 0, ...mono }}>{c.branch || '—'}{c.upstream ? ` → ${c.upstream}` : ''}</dd>
          {c.follows && <><dt>Updates from</dt><dd style={{ margin: 0 }}><span style={mono}>{c.follows.label || '—'}</span> · {c.follows.source === 'owner'
            ? `chosen by you${c.follows.set_at ? `, ${at(c.follows.set_at)}` : ''}` : 'the branch this checkout follows'}</dd></>}
          <dt>Behind</dt><dd style={{ margin: 0 }}>{behindWords(c)}{c.ahead ? ` · ${c.ahead} ahead` : ''} · {c.fetched_seconds_ago == null ? 'local comparison, ' : 'as of the last fetch, '}{ago(c.fetched_seconds_ago)}</dd>
          <dt>Working tree</dt><dd style={{ margin: 0 }}>{c.dirty == null ? 'unknown' : c.dirty ? <Tag c="var(--amber)">uncommitted changes</Tag> : 'clean'}</dd>
          <dt>Restart</dt><dd style={{ margin: 0 }}>{c.restart === 'self' ? 'Nerva can restart itself' : 'restart it the way it was started'}</dd>
          {/* Pinned trust is identifiers (the mode, a commit or key fingerprints); the fallback is a sentence. */}
          <dt>Trust</dt><dd style={{ margin: 0, ...(c.trust?.configured ? mono : noteS) }}>{c.trust?.configured ? `${c.trust.mode} · ${c.trust.commit ? short(c.trust.commit) : (c.trust.fingerprints || []).join(', ')}` : 'none pinned (nerva update trust)'}</dd>
          {c.target?.commit && <><dt>Target</dt><dd style={{ margin: 0 }}><span style={mono}>{short(c.target.commit)}</span> ({c.target.ref}) · signature {c.target.signature === 'verified'
            ? <Tag c="var(--green)">verified</Tag> : <Tag c="var(--amber)">{c.target.signature}{c.target.reason ? `: ${c.target.reason}` : ''}</Tag>}</dd></>}
          {c.lock?.held && <><dt>Lock</dt><dd style={{ margin: 0 }}>{c.lock.says}</dd></>}
          {flight && <><dt>In progress</dt><dd style={{ margin: 0 }}><Tag c="var(--amber)">{flight.kind} {flight.phase}</Tag> {short(flight.from)} → {short(flight.to)}{cutOff(flight)}{flight.action_needed ? ` · action needed: ${flight.action_needed}` : ''}</dd></>}
          {last && <><dt>Last</dt><dd style={{ margin: 0 }}>{last.kind} {short(last.from)} → {short(last.to)} · {last.result || last.phase}{last.reason ? ` (${last.reason})` : ''}{cutOff(last)}{last.action_needed ? ` · action needed: ${last.action_needed}` : ''}{last.detail ? ` · ${last.detail}` : ''}</dd></>}
          {(flight || last)?.restart_evidence && <><dt>Last restart</dt><dd style={{ margin: 0 }}>{restartWords((flight || last)!.restart_evidence!)}</dd></>}
        </dl>
      )}
      {how && c?.install !== 'git' && <OtherWay how={how} />}
      {c?.can_apply && !flight && <div style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}><Tag c="var(--green)">update available</Tag> plan it below, then request it: it runs once you accept its approval card</div>}
      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
        <button className="tool-btn" disabled={busy || c?.install !== 'git'} onClick={fetchNow}>check now</button>
        <button className="tool-btn" type="button" disabled={busy} onClick={toggleReceipts}>
          {receiptsOpen ? 'hide receipts' : 'receipt history'}
        </button>
        {receiptsOpen && (
          <button className="tool-btn" type="button" disabled={busy} onClick={loadReceipts}>
            refresh receipts
          </button>
        )}
        {!confirming
          ? <button className="tool-btn" disabled={busy || c?.restart !== 'self'} onClick={() => setConfirming(true)}>restart…</button>
          : (
            <span role="alertdialog" aria-label="confirm restart" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <span style={{ fontSize: 'var(--n-fs-meta)' }}>Restart Nerva now? Chats in progress are interrupted.</span>
              <button className="tool-btn" onClick={restart}>restart now</button>
              <button className="tool-btn" onClick={() => setConfirming(false)}>cancel</button>
            </span>
          )}
      </div>
      {(c?.can_apply || (c?.trust?.configured && c?.install === 'git')) && (
        <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          <input aria-label="update target" placeholder="tag or commit (blank: default target)" value={ref}
            onChange={(ev) => { setRef(ev.target.value); setPlan(null); }} style={{ ...mono, fontSize: 'var(--n-fs-meta)', minWidth: 0, flex: '1 1 160px' }} />
          <button className="tool-btn" disabled={busy} onClick={showPlan}>plan</button>
          {plan?.can_apply && <button className="tool-btn" disabled={busy} onClick={() => queueCard('/api/admin/ops/update/apply', ref.trim() ? { ref: ref.trim() } : {}, `update to ${short(plan.to)}`)}>request update</button>}
        </div>
      )}
      {c?.follows && c.install === 'git' && (
        <div style={{ display: 'flex', gap: 6, marginTop: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          <input aria-label="update channel" placeholder="take updates from another branch, such as origin/main" value={channel}
            onChange={(ev) => setChannel(ev.target.value)} style={{ ...mono, fontSize: 'var(--n-fs-meta)', minWidth: 0, flex: '1 1 160px' }} />
          <button className="tool-btn" disabled={busy || !channel.trim()} onClick={askChannel}>request channel</button>
          {c.follows.source === 'owner' && <button className="tool-btn" disabled={busy}
            onClick={() => queueCard('/api/admin/ops/update/channel', { branch: null }, 'take updates from the branch the checkout follows')}>follow the checkout again</button>}
        </div>
      )}
      {last?.kind === 'update' && last.result === 'verified' && !flight && (
        <button className="tool-btn" style={{ marginTop: 6 }} disabled={busy} onClick={() => queueCard('/api/admin/ops/update/rollback', {}, `roll back to ${short(last.from)}`)}>request rollback</button>
      )}
      {plan && (
        <div role="region" aria-label="update plan" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
          <div>{short(plan.from)} ({plan.from_version || '?'}) → {short(plan.to)} ({plan.to_version || '?'}) · {plan.commit_count_exact === false ? 'about ' : ''}{plan.commit_count} commit(s), {plan.file_count} file(s)</div>
          <div>signature: {plan.verdict?.trusted ? `verified (${plan.verdict.how}${plan.verdict.signer ? ` · ${plan.verdict.signer}` : ''})` : `unverified${plan.verdict?.reason ? ` (${plan.verdict.reason})` : ''}`}</div>
          <div>dependencies: {plan.dependencies.refused ? `lock refused: ${plan.dependencies.refused}` : plan.dependencies.command || 'lock unchanged'} · data: {plan.migrations_uncertain
            ? 'possible data migration (the changed files could not be scanned)'
            : plan.migrations.length ? `possible data migration in: ${plan.migrations.join(', ')}` : 'none expected: no store code changed'}</div>
          {plan.hud_bundle_changed ? <div>pages: change with this version, and go back with a rollback</div>
            : plan.frontend_changed && <div>pages: only their source changed; rebuild them after the update (docs/UPGRADE.md)</div>}
          {plan.commits.slice(0, 10).map((x) => <div key={x.sha} style={mono}>{short(x.sha)} {x.subject}</div>)}
          {plan.refused.length > 0 && <div style={{ color: 'var(--amber)' }}>refused: {plan.refused.join(', ')}</div>}
        </div>
      )}
      {flight?.log && flight.log.length > 0 && !live.action && (
        <pre aria-label="update log" style={{ ...mono, fontSize: 'var(--n-fs-meta)', maxHeight: 220, overflow: 'auto', background: 'var(--surface)', padding: 6, marginTop: 6 }}>{flight.log.join('\n')}</pre>
      )}
      {note && <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 4 }}>{note}</div>}
      {receiptsOpen && receiptsErr && (
        <div role="status" style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--amber)', marginTop: 6 }}>{receiptsErr}</div>
      )}
      {receiptsOpen && !receiptsErr && receiptRows && (
        <div role="region" aria-label="update receipt history" style={{ fontSize: 'var(--n-fs-meta)', marginTop: 6 }}>
          {receiptRows.length === 0 ? (
            <div style={{ color: 'var(--ink-2)' }}>no recorded update receipts</div>
          ) : (
            receiptRows.slice().reverse().slice(0, 20).map((r) => (
              <div key={r.id} style={{ padding: '2px 0', borderBottom: '1px solid var(--panel-line)' }}>
                <span style={mono}>{r.kind} {short(r.from)} → {short(r.to)}</span>
                {' · '}{r.result || r.phase || 'pending'}
                {r.data_restored ? ' · data restored' : r.data_restore_staged ? ' · data restore staged' : ''}
                {r.stash_restored ? ' · stash restored' : ''}
                {r.reason ? ` (${r.reason})` : ''}{cutOff(r)}
                {r.action_needed ? ` · action needed: ${r.action_needed}` : ''}
              </div>
            ))
          )}
        </div>
      )}
      <OpsLogView log={live} />
      {c && !c.can_apply && (
        <div style={{ fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)', marginTop: 6 }}>
          Updating from here is not available: {c.apply_refused.join('; ')}.
        </div>
      )}
    </Card>
    {c && <UninstallPanel />}
  </>);
}
