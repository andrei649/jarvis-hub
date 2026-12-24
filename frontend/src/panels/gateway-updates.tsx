/* H176 — Settings → Gateways: start the hub of a gateway, and update one or all of them.

   The hub that serves this page asks (agents/core/hub_gateway_updates.py); the other hub decides.
   It shows its own approval card, so nothing here approves anything: the page leads there. */
import React, { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { fmt } from '../frame/strings';
import { gatewayMessage, type GatewayStrings } from '../gateway-strings';
import { note } from '../panel-kit';
import { MONO } from '../theme/type';

const ADMIN = { admin: true };
const LOOK_MS = 4000;

export type Plan = {
  from: string; to: string; from_version: string; to_version: string; commit_count: number;
  commits: { sha: string; subject: string }[]; migrations: boolean; dependencies: boolean;
  can_apply: boolean; refused: string[]; fetch: string;
};
export type Restored = { gateway: string; label: string; state: string; message: string };
export type Update = {
  id: string; gateway: string; to: string; to_version: string; from_version: string; task_id: number | null;
  phase: 'asking' | 'waiting' | 'updating' | 'restoring' | 'done'; step: string; result: string | null;
  code: string; message: string; paused: boolean; trouble: { code: string; message: string } | null; restored: Restored[];
};
export type AllRow = { gateway: string; label: string; state: string; code: string; message: string; together_with?: string };

const short = (sha: string) => sha.slice(0, 12);
const version = (v: string, sha: string) => (v ? `${v} (${short(sha)})` : short(sha));
const word = (s: GatewayStrings, key: string, other: string) => {
  const known = (s as Record<string, unknown>)[key];
  return typeof known === 'string' ? known : other;
};

/** The updates asked for from this hub. Looked at again only while one is under way and in view. */
export function useUpdates(): { updates: Record<string, Update>; look: () => Promise<void> } {
  const [updates, setUpdates] = useState<Record<string, Update>>({});
  const look = useCallback(async () => {
    const said = await apiGet<{ updates?: Update[] }>('/api/gateways/updates', ADMIN);
    setUpdates(Object.fromEntries((said.updates || []).map((u) => [u.gateway, u])));
  }, []);
  const underWay = Object.values(updates).some((u) => u.phase !== 'done' && !u.paused);
  useEffect(() => { look().catch(() => {}); }, [look]);
  useEffect(() => {
    if (!underWay) return undefined;
    const timer = setInterval(() => { if (!document.hidden) look().catch(() => {}); }, LOOK_MS);
    return () => clearInterval(timer);
  }, [underWay, look]);
  return { updates, look };
}

/** What an update would change on that hub, as that hub says it. */
export function PlanView({ plan, s, busy, name, onAsk, onClose }: {
  plan: Plan; s: GatewayStrings; busy: boolean; name: string; onAsk: () => void; onClose: () => void;
}) {
  const current = plan.refused.includes('up_to_date');
  return (
    <div style={{ margin: 'var(--n-s-2) 0' }} role="group" aria-label={`${s.updatePlan}: ${name}`}>
      {plan.fetch !== 'ok' && <p style={note}>{fmt(s.notFetched, { code: plan.fetch })}</p>}
      {current ? <p>{s.upToDate}</p> : <>
        <p>{fmt(s.updateTo, { from: version(plan.from_version, plan.from), to: version(plan.to_version, plan.to), n: plan.commit_count })}</p>
        {plan.commits.length > 0 && <ul style={{ ...note, paddingLeft: 'var(--n-s-4)' }}>
          {plan.commits.map((c) => <li key={c.sha}><span style={MONO}>{c.sha.slice(0, 8)}</span> {c.subject}</li>)}
        </ul>}
        {plan.migrations && <p style={note}>{s.changesData}</p>}
        {plan.dependencies && <p style={note}>{s.changesPackages}</p>}
        {!plan.can_apply && <p role="alert">{fmt(s.updateRefusedThere, { why: plan.refused.map((r) => word(s, 'r_' + r, r)).join(' ') })}</p>}
        {plan.can_apply && <p style={note}>{s.asksThere}</p>}
      </>}
      {plan.can_apply && !current && <button type="button" className="tool-btn" disabled={busy} onClick={onAsk}
        aria-label={`${s.askUpdate}: ${name}`}>{s.askUpdate}</button>}{' '}
      <button type="button" className="tool-btn" onClick={onClose}>{s.close}</button>
    </div>);
}

/** How the last update of one gateway stands. */
export function UpdateState({ update, s, busy, name, onApprovals, onLook }: {
  update: Update; s: GatewayStrings; busy: boolean; name: string; onApprovals: () => void; onLook: () => void;
}) {
  const done = update.phase === 'done';
  const text = done ? word(s, 'u_' + update.result, s.u_unknown) : word(s, 'p_' + update.phase, s.p_updating);
  const why = done && update.code ? word(s, 'c_' + update.code, update.message) : '';
  // One line for each hub of the installation; the gateway itself alone adds nothing.
  const lines = update.restored.filter((line) => line.gateway !== update.gateway);
  return (
    <div style={{ ...note, margin: 'var(--n-s-1) 0' }} role="status" aria-label={`${s.update}: ${name}`}>
      {fmt(s.updateLine, { to: version(update.to_version, update.to) })} <strong>{text}</strong>{why && ` ${why}`}
      {!done && update.trouble && <div>{gatewayMessage(s, update.trouble)}</div>}
      {!done && update.paused && <div>{s.pausedNote}</div>}
      {lines.length > 0 && <ul style={{ paddingLeft: 'var(--n-s-4)' }}>
        {lines.map((line) => <li key={line.gateway}>{line.label}: {word(s, 'l_' + line.state, line.state)}
          {line.state === 'failed' && line.message && ` ${line.message}`}</li>)}
      </ul>}
      {!done && <div>
        {update.phase === 'waiting' && <button type="button" className="tool-btn" disabled={busy} onClick={onApprovals}
          aria-label={`${s.openApprovals}: ${name}`}>{s.openApprovals}</button>}{' '}
        {(update.paused || update.trouble) && <button type="button" className="tool-btn" disabled={busy} onClick={onLook}
          aria-label={`${s.checkAgain}: ${name}`}>{s.checkAgain}</button>}
      </div>}
    </div>);
}

/** Ask every hub, and see one line for each. */
export function UpdateAll({ s, run, busy, after }: {
  s: GatewayStrings; run: (name: string, work: () => Promise<string | void>) => Promise<void>; busy: string; after: () => Promise<void>;
}) {
  const [rows, setRows] = useState<AllRow[] | null>(null);
  const ask = () => run('all', async () => {
    setRows(null);
    setRows((await apiPost<{ results: AllRow[] }>('/api/gateways/updates', {}, ADMIN)).results);
    await after();
  });
  return (
    <section aria-label={s.updateAll} style={{ padding: 'var(--n-s-3) 0', borderTop: '1px solid var(--n-rule-2)' }}>
      <p style={note}>{s.updateAllNote}</p>
      <button type="button" className="tool-btn" disabled={!!busy} onClick={() => { void ask(); }}>
        {busy === 'all' ? s.asking : s.updateAll}</button>
      {rows && <ul role="status" style={{ ...note, paddingLeft: 'var(--n-s-4)' }}>
        {rows.map((row) => (
          <li key={row.gateway}>{row.gateway === 'local' ? s.thisHub : row.label}: {' '}
            {row.state === 'together' ? fmt(s.a_together, { name: row.together_with || '' })
              : word(s, 'a_' + row.state, row.state)}
            {(row.state === 'failed' || row.state === 'refused' || row.state === 'under_way') && row.code
              && ` ${word(s, 'r_' + row.code, word(s, 'c_' + row.code, gatewayMessage(s, row)))}`}</li>))}
      </ul>}
    </section>);
}
